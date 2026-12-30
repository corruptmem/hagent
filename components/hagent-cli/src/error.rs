//! A failed command: its code, its reason, what to do next, and its exit
//! status.

use std::fmt::Write as _;

use serde_json::{Number, Value, json};

use crate::table::{self, Command};

pub type Result<T> = std::result::Result<T, Failure>;

#[derive(Debug, PartialEq, Eq)]
pub struct Failure {
    pub code: String,
    pub reason: String,
    pub next: String,
    pub exit: u8,
    /// The seconds to wait before the next try, when the channel gives them.
    pub retry_after: Option<Number>,
}

impl Failure {
    /// A failure with a code of `table::CODES`.
    pub fn new(code: &str, reason: impl Into<String>) -> Self {
        let known = table::find_code(code);
        Self {
            code: code.to_owned(),
            reason: reason.into(),
            next: known.map_or("", |c| c.next).to_owned(),
            exit: known.map_or(10, |c| c.exit),
            retry_after: None,
        }
    }

    pub fn next(mut self, next: impl Into<String>) -> Self {
        self.next = next.into();
        self
    }

    pub fn usage(reason: impl Into<String>) -> Self {
        Self::new("usage", reason)
    }

    pub fn local(reason: impl Into<String>) -> Self {
        Self::new("local", reason)
    }

    /// A refusal of the channel: the HTTP status and the body, in one of the
    /// error shapes of design-machine section 4.
    pub fn refusal(status: u16, body: &[u8], retry_after: Option<&str>) -> Self {
        let json: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
        let (code, reason) = parts(&json);
        let reason = reason.unwrap_or_else(|| {
            let text = String::from_utf8_lossy(body);
            let text: String = text.chars().take(500).collect();
            format!("HTTP {status} {}", text.trim())
                .trim_end()
                .to_owned()
        });
        let mut found = match code.as_deref() {
            Some(code) if table::find_code(code).is_some() => Self::new(code, reason),
            other => {
                // A code of a provider or no code: the status gives the exit.
                let like = Self::new(status_code(status), reason);
                Self {
                    code: other.map_or_else(|| like.code.clone(), str::to_owned),
                    ..like
                }
            }
        };
        if found.reason.starts_with("tool_off") {
            "only the operator can turn on this group of tools; tell them what you need"
                .clone_into(&mut found.next);
        }
        match json.pointer("/error/retry_after") {
            Some(Value::Number(seconds)) => found.wait(Some(seconds.clone())),
            _ => found.wait(retry_after.and_then(seconds)),
        }
    }

    /// Tell the seconds to wait, when the channel gives them.
    pub fn wait(mut self, seconds: Option<Number>) -> Self {
        if let Some(seconds) = &seconds {
            self.next = format!("wait {seconds} s; {}", self.next);
        }
        self.retry_after = seconds;
        self
    }

    /// The JSON object for stderr with `--json`, on one line.
    pub fn json(&self) -> String {
        let body = json!({
            "code": self.code,
            "message": self.reason,
            "retry_after": self.retry_after,
            "next": self.next,
        });
        printable_json(&body.to_string())
    }

    /// The text for stderr.
    pub fn text(&self) -> String {
        let mut out = format!(
            "error: {}: {}\n",
            printable(&self.code),
            printable(&self.reason)
        );
        if !self.next.is_empty() {
            out.push_str("next: ");
            out.push_str(&printable(&self.next));
            out.push('\n');
        }
        out
    }
}

/// The seconds of a `Retry-After` header. Its other form is a date.
pub fn seconds(header: &str) -> Option<Number> {
    header.trim().parse::<u32>().ok().map(Number::from)
}

/// The hagent code and the reason of an error body.
fn parts(body: &Value) -> (Option<String>, Option<String>) {
    let text = |v: Option<&Value>| v.and_then(Value::as_str).map(str::to_owned);
    // HA REST: {"message": "<code>: <text>", "code": "<code>"}.
    // OTLP: {"code": <number>, "message": "<text>"}.
    let Some(error) = body.get("error").filter(|e| e.is_object()) else {
        let code = text(body.get("code"));
        let mut reason = text(body.get("message"));
        if let (Some(code), Some(found)) = (&code, &reason)
            && let Some(rest) = found.strip_prefix(&format!("{code}: "))
        {
            reason = Some(rest.to_owned());
        }
        return (code, reason);
    };
    let reason = text(error.get("message"));
    // A2A: the code is in the metadata of the ErrorInfo.
    let a2a = error
        .get("details")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .find_map(|d| text(d.pointer("/metadata/hagent_code")));
    // hagent and OpenAI have `code`. Anthropic has only `type`.
    let code = a2a
        .or_else(|| text(error.get("code")))
        .or_else(|| error.get("type").and_then(Value::as_str).map(anthropic));
    (code, reason)
}

/// The hagent code of an Anthropic error type. `permission_error` is
/// `model_not_allowed`: the model paths have no other refusal of this type.
fn anthropic(kind: &str) -> String {
    let code = match kind {
        "invalid_request_error" => "bad_request",
        "permission_error" => "model_not_allowed",
        "billing_error" => "budget_spent",
        "rate_limit_error" => "rate_limited",
        "request_too_large" => "too_large",
        "api_error" => "upstream_error",
        // Also not_supported and an unknown model: the message tells which.
        "not_found_error" => "not_supported",
        _ => kind,
    };
    code.to_owned()
}

fn status_code(status: u16) -> &'static str {
    match status {
        402 => "budget_spent",
        401 | 403 => "scope_denied",
        404 => "not_found",
        409 => "conflict",
        413 => "too_large",
        429 => "rate_limited",
        400..500 => "bad_request",
        _ => "upstream_error",
    }
}

/// A lost answer. A call with an effect says that its result is not known:
/// the program never sends it a second time.
pub fn lost(cmd: &Command, method: &str, mut failure: Failure) -> Failure {
    let effect = !matches!(method, "GET" | "HEAD");
    let safe = matches!(method, "PUT" | "DELETE");
    if effect && !safe {
        failure.reason = format!(
            "{}. The result is unknown: the channel can have done the call",
            failure.reason
        );
    }
    let again = if effect && !safe {
        "do not send it again before you know the result"
    } else {
        "you can send it again"
    };
    failure.next = [again, cmd.check]
        .iter()
        .filter(|t| !t.is_empty())
        .copied()
        .collect::<Vec<_>>()
        .join(". ");
    failure
}

/// `text` with each control character except the line end and the tab as an
/// escape: a text of another author must not control a terminal.
pub fn printable(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if c.is_control() && c != '\n' && c != '\t' {
            out.extend(c.escape_unicode());
        } else {
            out.push(c);
        }
    }
    out
}

/// JSON text with each control character as a JSON escape, so the value stays the
/// same. JSON itself allows DEL and the C1 characters with no escape.
pub fn printable_json(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if c.is_control() && c != '\n' && c != '\t' {
            let _ = write!(out, "\\u{:04x}", u32::from(c));
        } else {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn refusal(status: u16, body: &str) -> Failure {
        Failure::refusal(status, body.as_bytes(), None)
    }

    #[test]
    fn each_error_shape_gives_its_code() {
        let hagent = refusal(
            429,
            r#"{"error":{"code":"rate_limited","message":"slow","retry_after":60}}"#,
        );
        assert_eq!((hagent.code.as_str(), hagent.exit), ("rate_limited", 8));
        assert_eq!(hagent.reason, "slow");
        assert!(hagent.next.starts_with("wait 60 s; "));
        let ha = refusal(
            403,
            r#"{"message":"scope_denied: not yours","code":"scope_denied"}"#,
        );
        assert_eq!((ha.reason.as_str(), ha.exit), ("not yours", 6));
        let a2a = refusal(
            409,
            r#"{"error":{"code":409,"status":"X","message":"off","details":[{"metadata":{"hagent_code":"peer_off"}}]}}"#,
        );
        assert_eq!((a2a.code.as_str(), a2a.exit), ("peer_off", 9));
        let openai = refusal(
            402,
            r#"{"error":{"type":"insufficient_quota","code":"budget_spent","message":"x"}}"#,
        );
        assert_eq!(openai.exit, 7);
        let anthropic = refusal(
            402,
            r#"{"type":"error","error":{"type":"billing_error","message":"x"}}"#,
        );
        assert_eq!(
            (anthropic.code.as_str(), anthropic.exit),
            ("budget_spent", 7)
        );
        let otlp = refusal(400, r#"{"code":3,"message":"hagent: bad"}"#);
        assert_eq!((otlp.code.as_str(), otlp.exit), ("bad_request", 4));
    }

    #[test]
    fn an_unknown_code_keeps_its_name_and_takes_the_exit_of_the_status() {
        let found = refusal(
            400,
            r#"{"error":{"code":"context_length_exceeded","message":"long"}}"#,
        );
        assert_eq!(
            (found.code.as_str(), found.exit),
            ("context_length_exceeded", 4)
        );
        assert_eq!(refusal(503, "<html>").exit, 10);
        assert_eq!(refusal(503, "<html>").reason, "HTTP 503 <html>");
    }

    #[test]
    fn a_reason_cannot_control_the_terminal() {
        assert_eq!(printable("a\u{1b}[2Jb\nc"), "a\\u{1b}[2Jb\nc");
    }
}
