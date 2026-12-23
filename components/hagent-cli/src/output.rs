//! The output on stdout: the exact bytes of the channel with `--json`, else
//! text.

use std::fmt::Write as _;
use std::io::{self, Write};
use std::process;

use serde_json::Value;

use crate::error::{Failure, Result, printable};
use crate::table::Show;

/// The most characters of one cell of a row.
const CELL: usize = 200;
/// The fields that come first in the text of an object.
const FIRST: &[&str] = &[
    "id",
    "key",
    "entity_id",
    "agent_id",
    "name",
    "kind",
    "state",
    "text",
];

/// Write to stdout. A closed pipe (`... | head`) ends the program with 0:
/// the reader has what it wants.
pub fn write(data: &[u8]) -> Result<()> {
    let mut out = io::stdout().lock();
    match out.write_all(data).and_then(|()| out.flush()) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == io::ErrorKind::BrokenPipe => process::exit(0),
        Err(err) => Err(Failure::local(format!("stdout: {err}"))),
    }
}

/// Write `data` and a line end when it has none.
pub fn write_line(data: &[u8]) -> Result<()> {
    if data.ends_with(b"\n") {
        return write(data);
    }
    let mut line = data.to_vec();
    line.push(b'\n');
    write(&line)
}

/// The text of an answer.
pub fn text(show: Show, body: &Value) -> String {
    let mut out = String::new();
    match show {
        Show::Tree if body.as_object().is_some_and(serde_json::Map::is_empty) => {
            out.push_str("{}\n");
        }
        Show::Tree => tree(&mut out, body, 0),
        Show::Without(field) => {
            let mut body = body.clone();
            if let Some(map) = body.as_object_mut() {
                map.remove(field);
            }
            tree(&mut out, &body, 0);
        }
        Show::Rows(key, columns) => rows(&mut out, key, columns, body),
        Show::History => history(&mut out, body),
        Show::Services => services(&mut out, body),
        Show::Statistics => statistics(&mut out, body),
        Show::Answer => out = answer(body),
    }
    out
}

fn is_plain(value: &Value) -> bool {
    !value.is_object() && !value.is_array()
}

fn scalar(value: &Value) -> String {
    match value {
        Value::String(text) => printable(text),
        other => other.to_string(),
    }
}

/// `value` with one field on a line. A field with null stays out.
fn tree(out: &mut String, value: &Value, depth: usize) {
    let pad = "  ".repeat(depth);
    match value {
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            let place = |k: &str| FIRST.iter().position(|f| *f == k).unwrap_or(FIRST.len());
            keys.sort_by_key(|k| (place(k), k.as_str()));
            for key in keys {
                let field = &map[key];
                if !field.is_null() {
                    entry(out, &pad, &printable(key), field, depth);
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                let mut text = String::new();
                tree(&mut text, item, depth + 1);
                // The dash takes the place of the last indent.
                if text.len() > pad.len() + 2 && text.starts_with(' ') {
                    text.replace_range(pad.len()..pad.len() + 2, "- ");
                    out.push_str(&text);
                } else {
                    let _ = writeln!(out, "{pad}- {}", text.trim());
                }
            }
        }
        plain => {
            let _ = writeln!(out, "{pad}{}", scalar(plain));
        }
    }
}

fn entry(out: &mut String, pad: &str, key: &str, field: &Value, depth: usize) {
    match field {
        Value::String(text) if text.contains('\n') => {
            let _ = writeln!(out, "{pad}{key}: |");
            for line in printable(text).lines() {
                let _ = writeln!(out, "{pad}  {line}");
            }
        }
        Value::Array(items) if items.iter().all(is_plain) => {
            let _ = writeln!(out, "{pad}{key}: {}", printable(&field.to_string()));
        }
        Value::Object(map) if map.is_empty() => {
            let _ = writeln!(out, "{pad}{key}: {{}}");
        }
        Value::Object(_) | Value::Array(_) => {
            let _ = writeln!(out, "{pad}{key}:");
            tree(out, field, depth + 1);
        }
        plain => {
            let _ = writeln!(out, "{pad}{key}: {}", scalar(plain));
        }
    }
}

/// One cell: one line, no tab, at most `CELL` characters.
fn cell(value: Option<&Value>) -> String {
    let text = match value {
        None | Some(Value::Null) => return "-".to_owned(),
        Some(Value::String(text)) if text.is_empty() => return "-".to_owned(),
        Some(value) => scalar(value),
    };
    let text = text.replace('\n', "\\n").replace('\t', "\\t");
    let count = text.chars().count();
    if count <= CELL {
        return text;
    }
    let short: String = text.chars().take(CELL).collect();
    format!("{short}…(+{} characters)", count - CELL)
}

fn row(out: &mut String, cells: &[String]) {
    out.push_str(&cells.join("\t"));
    out.push('\n');
}

fn header(out: &mut String, columns: &[&str]) {
    let names: Vec<String> = columns
        .iter()
        .map(|c| c.trim_start_matches("attributes.").replace('.', "_"))
        .collect();
    row(out, &names);
}

fn at<'a>(item: &'a Value, path: &str) -> Option<&'a Value> {
    path.split('.').try_fold(item, |v, key| v.get(key))
}

fn rows(out: &mut String, key: &str, columns: &[&str], body: &Value) {
    let list = if key.is_empty() {
        Some(body)
    } else {
        body.get(key)
    };
    let Some(items) = list.and_then(Value::as_array) else {
        tree(out, body, 0);
        return;
    };
    if items.is_empty() {
        out.push_str("(none)\n");
    } else {
        header(out, columns);
        for item in items {
            let cells: Vec<String> = columns.iter().map(|c| cell(at(item, c))).collect();
            row(out, &cells);
        }
    }
    // The fields next to the list, for example next and truncated.
    if let Value::Object(map) = body {
        let mut rest = map.clone();
        rest.remove(key);
        rest.remove("object");
        tree(out, &Value::Object(rest), 0);
    }
}

/// HA history: a list of states for each entity. With `minimal_response`,
/// only the first and the last row name the entity.
fn history(out: &mut String, body: &Value) {
    let lists: Vec<&Vec<Value>> = body
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_array)
        .collect();
    if lists.iter().all(|l| l.is_empty()) {
        out.push_str("(none)\n");
        return;
    }
    header(out, &["entity_id", "last_changed", "state"]);
    for list in lists {
        let entity = cell(list.iter().find_map(|s| s.get("entity_id")));
        for state in list {
            let at = state
                .get("last_changed")
                .or_else(|| state.get("last_updated"));
            row(out, &[entity.clone(), cell(at), cell(state.get("state"))]);
        }
    }
}

fn services(out: &mut String, body: &Value) {
    let domains = body.as_array().map_or(&[][..], Vec::as_slice);
    if domains.is_empty() {
        out.push_str("(none)\n");
        return;
    }
    header(out, &["service", "name", "description"]);
    for domain in domains {
        let name = cell(domain.get("domain"));
        let found = domain.get("services").and_then(Value::as_object);
        for (service, spec) in found.into_iter().flatten() {
            row(
                out,
                &[
                    format!("{name}.{service}"),
                    cell(spec.get("name")),
                    cell(spec.get("description")),
                ],
            );
        }
    }
}

fn statistics(out: &mut String, body: &Value) {
    const COLUMNS: &[&str] = &["start", "mean", "min", "max", "state", "sum", "change"];
    let found = body.as_object();
    if found.is_none_or(|m| m.values().all(|v| v.as_array().is_none_or(Vec::is_empty))) {
        out.push_str("(none)\n");
        return;
    }
    let mut names = vec!["entity_id"];
    names.extend(COLUMNS);
    header(out, &names);
    for (entity, list) in found.into_iter().flatten() {
        for item in list.as_array().into_iter().flatten() {
            let mut cells = vec![entity.clone()];
            cells.extend(COLUMNS.iter().map(|c| cell(item.get(c))));
            row(out, &cells);
        }
    }
}

/// The text of a chat completion or of an Anthropic message.
fn answer(body: &Value) -> String {
    let chat = body.pointer("/choices/0/message/content");
    let mut out = match chat.or_else(|| body.get("content")) {
        Some(Value::String(text)) => text.clone(),
        Some(Value::Array(parts)) => parts
            .iter()
            .filter_map(|p| p.get("text").and_then(Value::as_str))
            .collect(),
        _ => String::new(),
    };
    if !out.is_empty() && !out.ends_with('\n') {
        out.push('\n');
    }
    out
}

/// Why a model answer is not whole, or `None`.
pub fn answer_note(body: &Value) -> Option<String> {
    let reason = body
        .pointer("/choices/0/finish_reason")
        .or_else(|| body.get("stop_reason"))
        .and_then(Value::as_str)?;
    match reason {
        "stop" | "end_turn" | "stop_sequence" => None,
        "length" | "max_tokens" => {
            Some("the answer stops at the output limit: raise --max-tokens".to_owned())
        }
        other => Some(format!(
            "the model stopped for the reason {}",
            printable(other)
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_tree_has_each_field_with_a_value() {
        let body = json!({
            "queued": 1, "dropped": 0,
            "items": [
                {"kind": "message", "id": "inbox-1", "deadline": null,
                 "data": {"text": "a\nqueued: 9", "list": [1, "b"]}},
                {"id": "inbox-2", "data": {}},
            ],
        });
        assert_eq!(
            text(Show::Tree, &body),
            "dropped: 0\nitems:\n  - id: inbox-1\n    kind: message\n    data:\n      \
             text: |\n        a\n        queued: 9\n      list: [1,\"b\"]\n  - id: inbox-2\n    \
             data: {}\nqueued: 1\n"
        );
        assert_eq!(text(Show::Tree, &json!([])), "");
        assert_eq!(text(Show::Tree, &json!({})), "{}\n");
    }

    #[test]
    fn rows_show_the_fields_next_to_the_list() {
        let show = Show::Rows("devices", &["address", "identity.name"]);
        let body = json!({"devices": [{"address": "A\tB"}], "truncated": true, "next": null});
        assert_eq!(
            text(show, &body),
            "address\tidentity_name\nA\\tB\t-\ntruncated: true\n"
        );
        assert_eq!(text(show, &json!({"devices": []})), "(none)\n");
        let long = json!([{"address": "x".repeat(201)}]);
        let long = text(Show::Rows("", &["address"]), &long);
        assert!(long.ends_with("…(+1 characters)\n"));
    }

    #[test]
    fn numbers_keep_their_digits() {
        let body: Value =
            serde_json::from_str(r#"{"a": 21.50, "b": 12345678901234567890}"#).unwrap();
        assert_eq!(
            text(Show::Tree, &body),
            "a: 21.50\nb: 12345678901234567890\n"
        );
    }

    #[test]
    fn a_model_answer_is_its_text() {
        let chat = json!({"choices": [{"message": {"content": "Hi"}, "finish_reason": "length"}]});
        assert_eq!(text(Show::Answer, &chat), "Hi\n");
        assert!(answer_note(&chat).is_some());
        let claude =
            json!({"content": [{"type": "text", "text": "Hi"}], "stop_reason": "end_turn"});
        assert_eq!(text(Show::Answer, &claude), "Hi\n");
        assert!(answer_note(&claude).is_none());
    }
}
