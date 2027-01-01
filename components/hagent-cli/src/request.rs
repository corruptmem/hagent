//! From the values of a command to the request of its route.

use std::fs::{self, File};
use std::io::Read;

use serde_json::{Map, Value, json};

use crate::args::{Args, json_or_text};
use crate::error::{Failure, Result};
use crate::http::quote;
use crate::table::{Arg, To};

// The channel's limit for a model request, including the encoded images.
pub const MODEL_BODY_LIMIT: usize = 32 * 1024 * 1024;
const DECISION_IMAGE_BYTES: usize = MODEL_BODY_LIMIT / 4 * 3;

#[derive(Debug)]
pub struct Built {
    pub method: &'static str,
    pub target: String,
    pub body: Option<Value>,
}

pub fn build(args: &Args) -> Result<Built> {
    let cmd = args.cmd;
    let mut routes = cmd.routes.iter().filter_map(|r| r.split_once(' '));
    let (method, route) = routes
        .next()
        .ok_or_else(|| Failure::local("a command with no route"))?;
    let mut path = cmd.path.unwrap_or(route).to_owned();
    // The same route with a start time.
    if let Some((_, timed)) = routes.find(|(_, p)| p.ends_with("/<time>"))
        && let Some(since) = args.text("since")
    {
        path = timed.replace("<time>", &segment("--since", since)?);
    }
    let mut query: Vec<(&str, String)> = Vec::new();
    let mut body = args.body_object()?;
    for (field, value) in cmd.fixed {
        body.insert((*field).to_owned(), json_or_text(value));
    }
    for arg in cmd.args {
        let values = args.all(arg.name);
        if values.is_empty() {
            continue;
        }
        match arg.to {
            To::Path => {
                let value = values.first().map_or_else(String::new, |v| plain(v));
                let name = format!("<{}>", arg.name);
                path = path.replace(&name, &segment(arg.value, &value)?);
            }
            To::Query(key) => {
                let texts: Vec<String> = values.iter().map(|v| plain(v)).collect();
                query.push((key, texts.join(",")));
            }
            To::Body(field) => {
                body.insert(field.to_owned(), field_value(arg, &values));
            }
            To::Part | To::Local => {}
        }
    }
    parts(args, &mut path, &mut query, &mut body)?;
    let query: Vec<String> = query
        .iter()
        .map(|(k, v)| format!("{k}={}", quote(v)))
        .collect();
    let target = if query.is_empty() {
        path
    } else {
        format!("{path}?{}", query.join("&"))
    };
    let body = cmd.takes_body().then_some(Value::Object(body));
    Ok(Built {
        method,
        target,
        body,
    })
}

/// One path segment. `.` and `..` are no names: they change the path.
fn segment(name: &str, value: &str) -> Result<String> {
    if value.is_empty() || value == "." || value == ".." {
        return Err(Failure::usage(format!("{name} is not valid: {value:?}")));
    }
    Ok(quote(value))
}

/// A value as query text.
fn plain(value: &Value) -> String {
    value
        .as_str()
        .map_or_else(|| value.to_string(), str::to_owned)
}

fn field_value(arg: &Arg, values: &[&Value]) -> Value {
    if arg.name == "choice" {
        return choices(values);
    }
    if arg.multi {
        return values.iter().copied().cloned().collect();
    }
    values[0].clone()
}

/// `LABEL` or `ID=LABEL`. A label with no ID gets `choice-<number>`.
fn choices(values: &[&Value]) -> Value {
    let id_like = |id: &str| {
        (1..=32).contains(&id.len())
            && id
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"_-".contains(&b))
    };
    let labels = values.iter().filter_map(|v| v.as_str());
    labels
        .enumerate()
        .map(|(n, label)| match label.split_once('=') {
            Some((id, text)) if id_like(id) => json!({"id": id, "label": text}),
            _ => json!({"id": format!("choice-{}", n + 1), "label": label}),
        })
        .collect()
}

/// The parts of a request that the table cannot say.
fn parts(
    args: &Args,
    path: &mut String,
    query: &mut Vec<(&str, String)>,
    body: &mut Map<String, Value>,
) -> Result<()> {
    let has = |name: &str| args.cmd.args.iter().any(|a| a.name == name);
    if path.contains("<domain>") {
        let name = args.text("name").unwrap_or_default();
        let (domain, service) = name.split_once('.').ok_or_else(|| {
            Failure::usage(format!(
                "{name:?} is not DOMAIN.SERVICE, for example light.turn_on"
            ))
        })?;
        *path = path
            .replace("<domain>", &segment("DOMAIN", domain)?)
            .replace("<service>", &segment("SERVICE", service)?);
        let entities = args.texts("entity");
        if !entities.is_empty() {
            body.insert("entity_id".to_owned(), json!(entities));
        }
    } else if has("entity") {
        let entities = args.texts("entity");
        if !entities.is_empty() {
            query.push(("filter_entity_id", entities.join(",")));
        }
    }
    if has("all-changes") && args.is_on("all-changes") {
        query.push(("significant_changes_only", "false".to_owned()));
    }
    if has("as-text")
        && args.is_on("as-text")
        && let Some(value) = body.get_mut("value")
    {
        // The words of the user: 1.0 stays 1.0.
        *value = Value::from(plain(value));
    }
    if has("values") {
        pairs(args, body)?;
    }
    if has("any-service") {
        scope(args, body);
    }
    if has("run-all") {
        rights(args, body);
    }
    if has("cpus") {
        limits(args, body)?;
    }
    if path == "/config-files/changes" {
        config_files(args, body)?;
    }
    if path == "/llm/openai/v1/decisions" {
        decision_input(args, body)?;
    }
    if path.contains("/message:") {
        message(args, body)?;
    }
    if path.starts_with("/messages") {
        // A draft can start empty, and a change needs one of two fields: the
        // channel wants the field in each case.
        if body.get("draft") == Some(&Value::Bool(true)) {
            body.entry("text").or_insert_with(|| Value::from(""));
        }
        if body.contains_key("final") && !body.contains_key("text") {
            body.entry("append").or_insert_with(|| Value::from(""));
        }
    }
    Ok(())
}

fn decision_input(args: &Args, body: &mut Map<String, Value>) -> Result<()> {
    let text = args.text("input");
    let images = args.texts("image");
    if (text.is_some() || !images.is_empty()) && body.contains_key("input") {
        return Err(Failure::usage(
            "INPUT and --image cannot be used when --body contains input",
        ));
    }
    if images.is_empty() {
        if let Some(text) = text {
            body.insert("input".to_owned(), Value::from(text));
        } else if !body.contains_key("input") {
            return Err(Failure::usage("give INPUT, --image, or input in --body"));
        }
        return Ok(());
    }
    let mut content = Vec::new();
    if let Some(text) = text {
        content.push(json!({"type": "input_text", "text": text}));
    }
    let mut remaining = DECISION_IMAGE_BYTES;
    for path in images {
        let on_error = |err| Failure::local(format!("--image {path:?}: {err}"));
        if !fs::metadata(path).map_err(on_error)?.is_file() {
            return Err(Failure::usage(format!(
                "--image {path:?} needs a regular file"
            )));
        }
        let mut bytes = Vec::new();
        File::open(path)
            .map_err(on_error)?
            .take(remaining as u64 + 1)
            .read_to_end(&mut bytes)
            .map_err(on_error)?;
        if bytes.len() > remaining {
            return Err(Failure::usage(format!(
                "--image {path:?}: images are too large together (limit 24 MiB before base64)"
            )));
        }
        let mime = match bytes.as_slice() {
            [0x89, b'P', b'N', b'G', 13, 10, 26, 10, ..] => "image/png",
            [0xff, 0xd8, 0xff, ..] => "image/jpeg",
            [
                b'R',
                b'I',
                b'F',
                b'F',
                _,
                _,
                _,
                _,
                b'W',
                b'E',
                b'B',
                b'P',
                ..,
            ] => "image/webp",
            data if data.starts_with(b"GIF87a") || data.starts_with(b"GIF89a") => "image/gif",
            _ => {
                return Err(Failure::usage(format!(
                    "--image {path:?} is not a PNG, JPEG, WebP or GIF image"
                )));
            }
        };
        remaining -= bytes.len();
        let mut url = format!("data:{mime};base64,");
        append_base64(&mut url, &bytes);
        content.push(json!({"type": "input_image", "image_url": url}));
    }
    body.insert(
        "input".to_owned(),
        json!([{"role": "user", "content": content}]),
    );
    Ok(())
}

fn append_base64(out: &mut String, bytes: &[u8]) {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    out.reserve(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let a = chunk[0];
        let b = chunk.get(1).copied().unwrap_or(0);
        let c = chunk.get(2).copied().unwrap_or(0);
        out.push(ALPHABET[usize::from(a >> 2)] as char);
        out.push(ALPHABET[usize::from((a & 3) << 4 | b >> 4)] as char);
        out.push(if chunk.len() >= 2 {
            ALPHABET[usize::from((b & 15) << 2 | c >> 6)] as char
        } else {
            '='
        });
        out.push(if chunk.len() == 3 {
            ALPHABET[usize::from(c & 63)] as char
        } else {
            '='
        });
    }
}

fn pairs(args: &Args, body: &mut Map<String, Value>) -> Result<()> {
    let mut values = Map::new();
    for pair in args.texts("values") {
        let (key, value) = pair
            .split_once('=')
            .ok_or_else(|| Failure::usage(format!("{pair:?} is not KEY=VALUE")))?;
        values.insert(key.to_owned(), json_or_text(value));
    }
    if values.is_empty() {
        if body.contains_key("values") {
            return Ok(());
        }
        return Err(Failure::usage("give one or more KEY=VALUE, or --body"));
    }
    let old = body
        .entry("values")
        .or_insert_with(|| Value::Object(Map::new()));
    match old.as_object_mut() {
        Some(old) => old.extend(values),
        None => *old = Value::Object(values),
    }
    Ok(())
}

/// The field `ha` of a scope request. `light.hall` is an entity. `light` and
/// `light.*` are the domain light.
fn scope(args: &Args, body: &mut Map<String, Value>) {
    let split = |name: &str| {
        let (mut entities, mut domains) = (Vec::new(), Vec::new());
        for target in args.texts(name) {
            match target.strip_suffix(".*") {
                Some(domain) => domains.push(domain),
                None if target.contains('.') => entities.push(target),
                None => domains.push(target),
            }
        }
        json!({"entities": entities, "domains": domains})
    };
    let names = ["read", "control", "service", "any-service"];
    if body.contains_key("ha") && !names.iter().any(|n| args.is_on(n)) {
        return;
    }
    let ha = json!({
        "read": split("read"),
        "control": split("control"),
        "services": {"any": args.is_on("any-service"), "allow": args.texts("service")},
    });
    body.insert("ha".to_owned(), ha);
}

/// The field `automations` of a request for rights on the automations.
fn rights(args: &Args, body: &mut Map<String, Value>) {
    let mut found = Map::new();
    for name in ["view", "propose"] {
        if args.is_on(name) {
            found.insert(name.to_owned(), Value::Bool(true));
        }
    }
    let run = args.texts("run");
    if args.is_on("run-all") {
        found.insert("run".to_owned(), Value::Bool(true));
    } else if !run.is_empty() {
        found.insert("run".to_owned(), json!(run));
    }
    if !(found.is_empty() && body.contains_key("automations")) {
        body.insert("automations".to_owned(), Value::Object(found));
    }
}

/// The field `limits` of a request for a larger machine.
fn limits(args: &Args, body: &mut Map<String, Value>) -> Result<()> {
    let mut found = Map::new();
    for (name, field) in [
        ("memory", "memory_mib"),
        ("disk", "disk_gib"),
        ("cpus", "cpus"),
        ("processes", "processes"),
    ] {
        if let Some(value) = args.all(name).first() {
            found.insert(field.to_owned(), (*value).clone());
        }
    }
    if !found.is_empty() {
        body.insert("limits".to_owned(), Value::Object(found));
    } else if !body.contains_key("limits") {
        return Err(Failure::usage(
            "give one or more of --memory, --disk, --cpus and --processes",
        ));
    }
    Ok(())
}

/// The field `files` of a change of config files.
fn config_files(args: &Args, body: &mut Map<String, Value>) -> Result<()> {
    let split = |name: &str| -> Result<Vec<(String, String)>> {
        let pairs = args.texts(name).into_iter().map(|pair| {
            let (path, value) = pair.split_once('=').ok_or_else(|| {
                Failure::usage(format!("--{name} {pair:?} has no = after the path"))
            })?;
            Ok((path.to_owned(), value.to_owned()))
        });
        pairs.collect()
    };
    let mut bases: Map<String, Value> = Map::new();
    for (path, digest) in split("base")? {
        bases.insert(path, Value::from(digest));
    }
    let mut files = Vec::new();
    for (path, local) in split("file")? {
        let content = std::fs::read(&local).map_err(|e| Failure::local(format!("{local}: {e}")))?;
        let content = String::from_utf8(content)
            .map_err(|_| Failure::usage(format!("{local} is not UTF-8 text")))?;
        let base = bases.remove(&path).unwrap_or(Value::Null);
        files.push(json!({"path": path, "base": base, "content": content}));
    }
    for path in args.texts("delete") {
        let base = bases
            .remove(path)
            .ok_or_else(|| Failure::usage(format!("--delete {path} needs --base {path}=DIGEST")))?;
        files.push(json!({"path": path, "base": base, "content": null}));
    }
    if let Some(path) = bases.keys().next() {
        return Err(Failure::usage(format!(
            "--base {path} has no --file or --delete for this path"
        )));
    }
    if files.is_empty() {
        if body.contains_key("files") {
            return Ok(());
        }
        return Err(Failure::usage("give --file or --delete, or --body"));
    }
    body.insert("files".to_owned(), Value::Array(files));
    Ok(())
}

/// The `SendMessageRequest` of A2A 1.0.
fn message(args: &Args, body: &mut Map<String, Value>) -> Result<()> {
    let Some(text) = args.text("text") else {
        if body.contains_key("message") {
            return Ok(());
        }
        return Err(Failure::usage("give the text of the message, or --body"));
    };
    let mut message = json!({
        "messageId": random_id()?,
        "role": "ROLE_USER",
        "parts": [{"text": text}],
    });
    for (name, field) in [("context", "contextId"), ("task", "taskId")] {
        if let Some(id) = args.text(name) {
            message[field] = Value::from(id);
        }
    }
    body.insert("message".to_owned(), message);
    Ok(())
}

fn random_id() -> Result<String> {
    let mut bytes = [0_u8; 16];
    File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut bytes))
        .map_err(|e| Failure::local(format!("/dev/urandom: {e}")))?;
    Ok(format!("{:032x}", u128::from_ne_bytes(bytes)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::args::parse_line;

    fn built(line: &[&str]) -> (String, Value) {
        let found = build(&parse_line(line).unwrap()).unwrap();
        (
            format!("{} {}", found.method, found.target),
            found.body.unwrap_or(Value::Null),
        )
    }

    #[test]
    fn paths_and_queries() {
        let (route, body) = built(&["inbox", "read", "--wait", "5", "--limit", "1"]);
        assert_eq!(route, "GET /inbox?wait=5&limit=1");
        assert_eq!(body, Value::Null);
        assert_eq!(
            built(&["inbox", "read", "--inbox", "sensors"]).0,
            "GET /inbox?inbox=sensors"
        );
        let line = [
            "ha",
            "get-history",
            "--since",
            "2026-12-10T10:00:00+00:00",
            "--entity",
        ];
        let line = [
            &line[..],
            &["light.a", "--entity", "light.b", "--all-changes"],
        ]
        .concat();
        assert_eq!(
            built(&line).0,
            "GET /ha/api/history/period/2026-12-10T10%3A00%3A00%2B00%3A00\
             ?filter_entity_id=light.a%2Clight.b&significant_changes_only=false"
        );
        assert_eq!(built(&["ha", "get-logbook"]).0, "GET /ha/api/logbook");
        assert_eq!(built(&["pin", "remove", "a/b"]).0, "DELETE /pins/a%2Fb");
        assert_eq!(
            built(&["agent", "cancel-task", "b4", "t/1"]).0,
            "POST /a2a/b4/tasks/t%2F1:cancel"
        );
        assert!(build(&parse_line(&["pin", "remove", ".."]).unwrap()).is_err());
    }

    #[test]
    fn bodies_of_the_automations() {
        let line = ["request", "create-automations", "--reason", "r", "--view"];
        let one = [&line[..], &["--run", "automation.a"]].concat();
        assert_eq!(
            built(&one).1,
            json!({"kind": "automations", "reason": "r",
                "automations": {"view": true, "run": ["automation.a"]}})
        );
        let all = [&line[..], &["--run-all", "--propose"]].concat();
        assert_eq!(
            built(&all).1["automations"],
            json!({"view": true, "run": true, "propose": true})
        );
        assert_eq!(
            built(&["automation", "turn-off", "automation.a"]),
            (
                "POST /automations/automation.a/run".to_owned(),
                json!({"action": "turn_off"})
            )
        );
        let line = ["automation", "trigger", "automation.a"];
        let line = [&line[..], &["--skip-conditions", "off"]].concat();
        assert_eq!(
            built(&line).1,
            json!({"action": "trigger", "skip_condition": false})
        );
        let line = ["automation", "update", "automation.a", "--base", "12"];
        let line = [&line[..], &["--reason", "r", "--config", "{\"alias\":1}"]].concat();
        assert_eq!(
            built(&line),
            (
                "PUT /automations/automation.a".to_owned(),
                json!({"base": "12", "reason": "r", "config": {"alias": 1}})
            )
        );
    }

    #[test]
    fn bodies_of_the_limits() {
        let line = ["request", "create-limits", "--reason", "r"];
        let more = [&line[..], &["--memory", "2048", "--cpus", "1.5"]].concat();
        assert_eq!(
            built(&more).1,
            json!({"kind": "limits", "reason": "r",
                "limits": {"memory_mib": 2048, "cpus": 1.5}})
        );
        let all = [&line[..], &["--disk", "20", "--processes", "4000"]].concat();
        assert_eq!(
            built(&all).1["limits"],
            json!({"disk_gib": 20, "processes": 4000})
        );
        assert!(build(&parse_line(&line).unwrap()).is_err());
        assert_eq!(
            built(&["self", "get-limits"]).0,
            "GET /self/limits".to_owned()
        );
    }

    /// HA renders `variables` in their order. A comparison of two objects does
    /// not see the order, so the test compares the text.
    #[test]
    fn the_keys_of_a_body_keep_their_order() {
        let config = r#"{"variables":{"z":2,"a":"{{ z + 1 }}"},"alias":"A"}"#;
        let line = ["automation", "create", "--reason", "r", "--config", config];
        assert!(built(&line).1.to_string().contains(config));
        let whole = format!(r#"{{"reason":"r","config":{config}}}"#);
        let line = ["api", "POST", "/automations", "--body", &whole];
        let body = parse_line(&line).unwrap().body_object().unwrap();
        assert_eq!(serde_json::Value::Object(body).to_string(), whole);
    }

    #[test]
    fn bodies() {
        let line = [
            "inbox", "add", "tank", "--inbox", "sensors", "--data", "[2]",
        ];
        assert_eq!(
            built(&[&line[..], &["Low", "--merge"]].concat()),
            (
                "POST /inbox/items".to_owned(),
                json!({"name": "tank", "text": "Low", "inbox": "sensors",
                       "data": [2], "merge": true})
            )
        );
        assert_eq!(
            built(&["inbox", "add", "tank", "--key", "7"]).1,
            json!({"name": "tank", "key": "7"})
        );
        let line = [
            "message", "ask", "Now?", "--title", "T", "--choice", "yes=Yes", "--choice",
        ];
        let line = [&line[..], &["Not = now"]].concat();
        assert_eq!(
            built(&line).1,
            json!({"text": "Now?", "title": "T", "choices": [
                {"id": "yes", "label": "Yes"}, {"id": "choice-2", "label": "Not = now"}]})
        );
        assert_eq!(
            built(&["message", "post", "x", "--to", "a", "--to", "b"]).1,
            json!({"text": "x", "to": ["a", "b"]})
        );
        assert_eq!(
            built(&["message", "finish", "post-1"]).1,
            json!({"append": "", "final": true})
        );
        assert_eq!(
            built(&["message", "draft"]).1,
            json!({"text": "", "draft": true})
        );
        assert_eq!(
            built(&["output", "set-values", "a=1.50", "b=on", "c=false"])
                .1
                .to_string(),
            r#"{"values":{"a":1.50,"b":"on","c":false}}"#
        );
        assert_eq!(
            built(&["output", "set-value", "a", "42", "--as-text"]).1,
            json!({"value": "42"})
        );
        let line = [
            "ha",
            "call-service",
            "light.turn_on",
            "--entity",
            "light.a",
            "--body",
        ];
        let line = [&line[..], &[r#"{"brightness": 3}"#, "--response"]].concat();
        let (route, body) = built(&line);
        assert_eq!(
            route,
            "POST /ha/api/services/light/turn_on?return_response=true"
        );
        assert_eq!(body, json!({"brightness": 3, "entity_id": ["light.a"]}));
        let line = [
            "request", "create", "--reason", "r", "--read", "light", "--read", "light.a",
        ];
        assert_eq!(
            built(&line).1,
            json!({"kind": "ha_scope", "reason": "r", "ha": {
                "read": {"entities": ["light.a"], "domains": ["light"]},
                "control": {"entities": [], "domains": []},
                "services": {"any": false, "allow": []}}})
        );
        let line = [
            "request",
            "create-egress",
            "--reason",
            "r",
            "--host",
            "a.example:443",
            "--host",
            "*.b.example:443",
            "--inbox",
            "net",
        ];
        assert_eq!(
            built(&line).1,
            json!({"kind": "egress", "reason": "r", "inbox": "net",
                "egress": ["a.example:443", "*.b.example:443"]})
        );
        assert_eq!(
            built(&["request", "create-radio", "--reason", "r"]).1,
            json!({"kind": "radio", "reason": "r"})
        );
        let body = built(&["agent", "send", "b4", "Hi", "--task", "t"]).1;
        assert_eq!(body["message"]["taskId"], "t");
        assert_eq!(body["message"]["parts"][0]["text"], "Hi");
        assert_eq!(built(&["repo", "sync", "a"]).1, Value::Null);
    }
}
