//! The HA WebSocket of the channel: a list of commands, or one command.

use std::io;
use std::time::{Duration, Instant};

use serde_json::value::RawValue;
use serde_json::{Deserializer, Map, Value, json};
use tungstenite::client::IntoClientRequest;
use tungstenite::http::HeaderValue;
use tungstenite::{Error, HandshakeError, Message, WebSocket};

use crate::args::Args;
use crate::error::{Failure, Result, lost, printable_json};
use crate::http::{self, Conn, broken};
use crate::output;
use crate::run::{one_line, wait};
use crate::signals;

/// The host is only for the header: the connection is open already.
const URL: &str = "ws://127.0.0.1:3180/ha/api/websocket";

fn fault(err: Error) -> Failure {
    match err {
        Error::Io(err) => broken(&err),
        Error::Http(response) => {
            let body = response.body().as_deref().unwrap_or_default();
            let retry = response.headers().get("retry-after");
            let retry = retry.and_then(|v| v.to_str().ok());
            Failure::refusal(response.status().as_u16(), body, retry)
        }
        Error::ConnectionClosed | Error::AlreadyClosed => {
            Failure::new("no_answer", "the channel closed the WebSocket")
        }
        other => Failure::new("no_answer", format!("the WebSocket failed: {other}")),
    }
}

/// The next text of the channel. `None` when the channel closed.
fn next(socket: &mut WebSocket<Conn>) -> std::result::Result<Option<String>, Error> {
    loop {
        match socket.read() {
            Ok(Message::Text(text)) => return Ok(Some(text.as_str().to_owned())),
            Ok(Message::Close(_)) => return Ok(None),
            // The crate answers a ping.
            Ok(_) => {}
            Err(Error::Io(err)) if err.kind() == io::ErrorKind::Interrupted => {}
            Err(err) => return Err(err),
        }
    }
}

fn open(limit: Duration) -> Result<WebSocket<Conn>> {
    let conn = http::connect()?;
    conn.set_wait(limit)
        .and_then(|()| signals::watch(&conn))
        .map_err(|e| Failure::local(e.to_string()))?;
    let mut request = URL.into_client_request().map_err(fault)?;
    if let Some(value) = http::traceparent().and_then(|v| HeaderValue::from_str(&v).ok()) {
        request.headers_mut().insert("traceparent", value);
    }
    let (mut socket, _) = tungstenite::client(request, conn).map_err(|err| match err {
        HandshakeError::Failure(err) => fault(err),
        HandshakeError::Interrupted(_) => {
            Failure::new("timeout", "the channel sent nothing in time")
        }
    })?;
    // The channel knows the machine from its socket: the token has no use.
    let hello = [
        None,
        Some(json!({"type": "auth", "access_token": "machine"})),
    ];
    for (message, want) in hello.into_iter().zip(["auth_required", "auth_ok"]) {
        if let Some(message) = message {
            socket.send(text(&message)).map_err(fault)?;
        }
        let answer = next(&mut socket).map_err(fault)?.unwrap_or_default();
        let answer: Value = serde_json::from_str(&answer).unwrap_or(Value::Null);
        if answer["type"] != want {
            let reason = answer["message"].as_str().unwrap_or("no handshake");
            return Err(Failure::new("no_answer", reason));
        }
    }
    Ok(socket)
}

fn text(message: &Value) -> Message {
    Message::text(message.to_string())
}

fn listen() -> Result<()> {
    signals::listen(|| ()).map_err(|e| Failure::local(e.to_string()))
}

fn stopped_or(failure: Failure) -> Failure {
    signals::signal().map_or(failure, signals::stopped)
}

/// The refusal in a result, or `None`.
fn refused(answer: &Value) -> Option<Failure> {
    (answer["type"] == "result" && answer["success"] == false)
        .then(|| Failure::refusal(400, answer.to_string().as_bytes(), None))
}

pub fn statistics(args: &Args) -> Result<()> {
    let mut command = json!({
        "id": 1,
        "type": "recorder/statistics_during_period",
        "start_time": args.text("since"),
        "statistic_ids": args.texts("entity"),
        "period": args.text("period").unwrap_or("hour"),
    });
    if let Some(until) = args.text("until") {
        command["end_time"] = until.into();
    }
    listen()?;
    let ask = || -> Result<String> {
        let mut socket = open(wait(args))?;
        socket.send(text(&command)).map_err(fault)?;
        next(&mut socket)
            .map_err(fault)?
            .ok_or_else(|| fault(Error::ConnectionClosed))
    };
    let answer = ask().map_err(stopped_or)?;
    let json: Value = serde_json::from_str(&answer)
        .map_err(|e| Failure::new("no_answer", format!("no JSON answer: {e}")))?;
    if let Some(failure) = refused(&json) {
        return Err(failure);
    }
    if args.json {
        // The bytes of the field, not a new form of them.
        let parts: std::collections::BTreeMap<String, &RawValue> =
            serde_json::from_str(&answer).unwrap_or_default();
        let raw = parts.get("result").map_or("null", |r| r.get());
        return output::write_line(raw.as_bytes());
    }
    output::write(output::text(args.cmd.show, &json["result"]).as_bytes())
}

/// The commands of the user, each with an id.
fn read_commands(raw: &str) -> Result<Vec<Map<String, Value>>> {
    let mut found = Vec::new();
    for value in Deserializer::from_str(raw).into_iter::<Value>() {
        let value = value.map_err(|e| Failure::usage(format!("JSON: {e}")))?;
        let list = match value {
            Value::Array(items) => items,
            one => vec![one],
        };
        for item in list {
            match item {
                Value::Object(map) if map.get("type").is_some_and(Value::is_string) => {
                    found.push(map);
                }
                other => {
                    return Err(Failure::usage(format!(
                        "a command is a JSON object with a type, not {other}"
                    )));
                }
            }
        }
    }
    if found.is_empty() {
        return Err(Failure::usage("give one or more commands"));
    }
    // HA wants ids that go up. So an id of the user moves the later ones.
    let mut last = 0;
    for command in &mut found {
        if let Some(id) = command.get("id") {
            let id = id.as_u64().filter(|id| *id > last);
            last = id.ok_or_else(|| Failure::usage("each id must be a number above the last"))?;
        } else {
            last += 1;
            command.insert("id".to_owned(), last.into());
        }
    }
    Ok(found)
}

pub fn commands(args: &Args) -> Result<()> {
    let commands = read_commands(args.text("commands").unwrap_or_default())?;
    let kind = |c: &Map<String, Value>| c["type"].as_str().unwrap_or_default().to_owned();
    let stays = commands.iter().any(|c| kind(c).starts_with("subscribe_"));
    let effect = commands.iter().any(|c| kind(c) == "call_service");
    let end = args.end()?;
    let most = args.number("limit");
    listen()?;
    let mut socket = open(wait(args)).map_err(stopped_or)?;
    // A cut connection after this point leaves a service call unknown.
    let method = if effect { "POST" } else { "GET" };
    let cut = |failure: Failure| lost(args.cmd, method, failure);
    for command in commands.iter().cloned() {
        socket
            .send(text(&Value::Object(command)))
            .map_err(|e| cut(fault(e)))?;
    }
    let mut open: Vec<&Value> = commands.iter().map(|c| &c["id"]).collect();
    let mut first_refusal = None;
    let mut events = 0.0;
    loop {
        if open.is_empty() && (!stays || first_refusal.is_some()) {
            break;
        }
        let left = end.map(|e| e.saturating_duration_since(Instant::now()));
        if left.is_some_and(|l| l.is_zero()) {
            break;
        }
        // A subscription can be quiet for a long time.
        let limit = if open.is_empty() {
            None
        } else {
            Some(wait(args))
        };
        let ready = match (left, limit) {
            (Some(a), Some(b)) => socket.get_ref().set_wait(a.min(b)),
            (Some(a), None) | (None, Some(a)) => socket.get_ref().set_wait(a),
            (None, None) => socket.get_ref().set_no_wait_limit(),
        };
        ready.map_err(|e| Failure::local(e.to_string()))?;
        let answer = match next(&mut socket) {
            Ok(Some(answer)) => answer,
            other => {
                let timed_out = matches!(&other, Err(Error::Io(e)) if http::is_timeout(e));
                // The system can end the wait a little before --for ends.
                if timed_out && left.is_some_and(|l| limit.is_none_or(|b| l <= b)) {
                    continue;
                }
                if signals::signal().is_some() && open.is_empty() {
                    break;
                }
                let failure = other
                    .err()
                    .map_or_else(|| fault(Error::ConnectionClosed), fault);
                return Err(stopped_or(cut(failure)));
            }
        };
        if args.json {
            output::write_line(answer.as_bytes())?;
        } else {
            output::write_line(printable_json(&one_line(&answer)).as_bytes())?;
        }
        let json: Value = serde_json::from_str(&answer).unwrap_or(Value::Null);
        open.retain(|id| **id != json["id"] || json["type"] == "event");
        if first_refusal.is_none() {
            first_refusal = refused(&json);
        }
        if json["type"] == "event" {
            events += 1.0;
            if most.is_some_and(|m| events >= m) {
                break;
            }
        }
    }
    let _ = socket.close(None);
    let _ = socket.flush();
    first_refusal.map_or(Ok(()), Err)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_command_gets_an_id() {
        let ids = |raw: &str| -> Vec<u64> {
            let found = read_commands(raw).unwrap();
            found.iter().filter_map(|c| c["id"].as_u64()).collect()
        };
        let raw = r#"{"type":"ping"} {"type":"ping","id":5}
                     [{"type":"ping"},{"type":"ping"}]"#;
        assert_eq!(ids(raw), [1, 5, 6, 7]);
        for raw in [
            "",
            "[]",
            "{}",
            "1",
            "{",
            r#"[{"type":"a","id":2},{"type":"a","id":2}]"#,
        ] {
            assert_eq!(read_commands(raw).err().map(|f| f.exit), Some(2), "{raw}");
        }
    }
}
