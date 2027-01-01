//! The commands: they send the requests and print the answers.

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::Path;
use std::sync::mpsc::{self, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::value::RawValue;
use serde_json::{Map, Value, json};

use crate::args::{Args, not_a_terminal, read_stdin};
use crate::error::{Failure, Result, lost, printable, printable_json, seconds};
use crate::http::{self, Body, Request, Response, Watch, broken};
use crate::output;
use crate::request::{Built, MODEL_BODY_LIMIT, build};
use crate::signals;
use crate::socket;
use crate::table::{Run, Show, list_hint};

const JSON: &str = "application/json";
/// The time between two changes of a draft.
const DRAFT_STEP: Duration = Duration::from_secs(1);
/// The app closes a draft with no change for 10 minutes.
const DRAFT_ALIVE: Duration = Duration::from_secs(240);
/// The most characters of a message, as in the app.
const MAX_MESSAGE_TEXT: usize = 64_000;

pub fn run(args: &Args) -> Result<()> {
    match args.cmd.run {
        Run::Call => call(args),
        Run::Inbox => inbox(args),
        Run::Ack => ack(args),
        Run::Download => download(args),
        Run::Upload => upload(args),
        Run::Draft => draft(args),
        Run::Model => model(args),
        Run::Events(counted) => events(args, counted),
        Run::Statistics => socket::statistics(args),
        Run::Commands => socket::commands(args),
        Run::Api => api(args),
        Run::PeerCall => peer_call(args),
        Run::ConfigFile => config_file(args),
    }
}

pub fn wait(args: &Args) -> Duration {
    args.wait.unwrap_or(Duration::from_secs(args.cmd.wait))
}

fn header(name: &str, value: &str) -> (String, String) {
    (name.to_owned(), value.to_owned())
}

/// Send one request. The program never sends a request a second time.
fn send(args: &Args, request: &Request) -> Result<Response> {
    let conn = http::connect()?;
    http::send(conn, request).map_err(|e| stopped_or(lost(args.cmd, request.method, e)))
}

/// As `send`. A status of 400 or above is a failure.
fn exchange(args: &Args, request: &Request) -> Result<Response> {
    let response = send(args, request)?;
    if response.status >= 400 {
        return Err(missing(args, response.refusal()));
    }
    Ok(response)
}

/// A `not_found` names the commands that list the targets.
fn missing(args: &Args, mut failure: Failure) -> Failure {
    // An app with no route for this command.
    if args.cmd.routes == ["GET /inboxes"] && failure.code == "not_supported" {
        "the hagent app is too old to list inboxes".clone_into(&mut failure.reason);
        return failure
            .next("ask the operator to update the app; inbox read --inbox NAME still works");
    }
    match list_hint(args.cmd.noun) {
        Some(hint) if failure.code == "not_found" => failure.next(hint),
        _ => failure,
    }
}

/// The failure of the signal when one came, else `failure`.
fn stopped_or(failure: Failure) -> Failure {
    signals::signal().map_or(failure, signals::stopped)
}

fn send_json(args: &Args, built: &Built, watch: Watch) -> Result<Vec<u8>> {
    let body = built.body.as_ref().map(ToString::to_string);
    if built.target == "/llm/openai/v1/decisions"
        && body
            .as_ref()
            .is_some_and(|body| body.len() > MODEL_BODY_LIMIT)
    {
        return Err(Failure::usage(
            "the decision request exceeds 32 MiB after encoding; use smaller images or less text",
        ));
    }
    let mut headers = Vec::new();
    if body.is_some() {
        headers.push(header("Content-Type", JSON));
    }
    if built.target.starts_with("/a2a/") {
        headers.push(header("A2A-Version", "1.0"));
    }
    let request = Request {
        method: built.method,
        target: &built.target,
        headers: &headers,
        body: body.as_deref().map(str::as_bytes),
        wait: if args.cmd.run == Run::Inbox && args.wait.is_none() {
            wait(args) + args.seconds("wait")?.unwrap_or_default()
        } else {
            wait(args)
        },
        watch,
        end: None,
    };
    let mut response = exchange(args, &request)?;
    response.read().map_err(|e| lost(args.cmd, built.method, e))
}

fn print(args: &Args, body: &[u8]) -> Result<()> {
    if body.is_empty() {
        return if args.json {
            Ok(())
        } else {
            output::write(b"done\n")
        };
    }
    if args.json {
        return output::write_line(body);
    }
    match serde_json::from_slice(body) {
        Ok(json) => output::write(output::text(args.cmd.show, &json).as_bytes()),
        Err(_) => output::write_line(printable(&String::from_utf8_lossy(body)).as_bytes()),
    }
}

fn call(args: &Args) -> Result<()> {
    let body = send_json(args, &build(args)?, Watch::No)?;
    print(args, &body)
}

fn listen() -> Result<()> {
    signals::listen(|| ()).map_err(|e| Failure::local(e.to_string()))
}

fn inbox(args: &Args) -> Result<()> {
    listen()?;
    let body = send_json(args, &build(args)?, Watch::Answer)?;
    print(args, &body)
}

fn ack(args: &Args) -> Result<()> {
    let body = send_json(args, &build(args)?, Watch::No)?;
    print(args, &body)?;
    let json: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
    let text = |v: &Value, key: &str| v[key].as_str().unwrap_or("?").to_owned();
    if let Some(item) = json["refused"].as_array().and_then(|r| r.first()) {
        let reason = format!("{} is {}", text(item, "id"), text(item, "state"));
        let failure = Failure::new(&text(item, "code"), reason);
        // The other code of a refused item is of an open invocation item.
        return Err(if failure.code == "bad_request" {
            failure.next("an invocation item ends with its result, not with an ack")
        } else {
            failure
        });
    }
    if let Some(id) = json["not_found"].as_array().and_then(|n| n.first()) {
        let id = id.as_str().unwrap_or("?");
        return Err(Failure::new("not_found", format!("no inbox item {id}")));
    }
    Ok(())
}

// -------------------------------------------------------------------- files

fn copy(body: &mut Body, mut sink: impl FnMut(&[u8]) -> Result<()>) -> Result<u64> {
    let mut buf = vec![0; 64 * 1024];
    let mut total = 0;
    loop {
        let count = body.read(&mut buf).map_err(|e| broken(&e))?;
        if count == 0 {
            return Ok(total);
        }
        sink(&buf[..count])?;
        total += count as u64;
    }
}

fn download(args: &Args) -> Result<()> {
    let built = build(args)?;
    let request = Request {
        method: built.method,
        target: &built.target,
        headers: &[],
        body: None,
        wait: wait(args),
        watch: Watch::No,
        end: None,
    };
    let mut response = exchange(args, &request)?;
    let Some(path) = args.text("output") else {
        return copy(&mut response.body, output::write).map(|_| ());
    };
    save(&mut response.body, path)
}

/// Write the body to the file `path`.
fn save(body: &mut Body, path: &str) -> Result<()> {
    // A cut answer must not leave a half file with the name.
    let part = format!("{path}.part-{}", std::process::id());
    let fault = |e: io::Error| Failure::local(format!("{path}: {e}"));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&part)
        .map_err(fault)?;
    let done = copy(body, |data| file.write_all(data).map_err(fault))
        .and_then(|size| fs::rename(&part, path).map_err(fault).map(|()| size));
    match done {
        Ok(size) => output::write(format!("{size} bytes in {}\n", printable(path)).as_bytes()),
        Err(err) => {
            let _ = fs::remove_file(&part);
            Err(err)
        }
    }
}

/// A config file of HA. With `--output`, the content goes into the file and the
/// other facts to stdout.
fn config_file(args: &Args) -> Result<()> {
    let body = send_json(args, &build(args)?, Watch::No)?;
    let Some(path) = args.text("output") else {
        return print(args, &body);
    };
    let mut json: Value =
        serde_json::from_slice(&body).map_err(|e| Failure::local(format!("the answer: {e}")))?;
    let content = json.as_object_mut().and_then(|o| o.remove("content"));
    let Some(Value::String(content)) = content else {
        return Err(Failure::local("the answer has no content"));
    };
    fs::write(path, content).map_err(|e| Failure::local(format!("{path}: {e}")))?;
    print(args, json.to_string().as_bytes())
}

fn upload(args: &Args) -> Result<()> {
    let path = args.text("path").unwrap_or_default();
    let mut built = build(args)?;
    let content = if path == "-" {
        read_stdin()?
    } else {
        fs::read(path).map_err(|e| Failure::local(format!("{path}: {e}")))?
    };
    // An image output has neither flag: the app reads the type from the bytes.
    let has = |name: &str| args.cmd.args.iter().any(|a| a.name == name);
    if has("name") && args.text("name").is_none() {
        let name = Path::new(path).file_name().filter(|_| path != "-");
        let name = name.ok_or_else(|| Failure::usage("stdin needs --name"))?;
        let name = http::quote(&name.to_string_lossy());
        built.target = format!("{}?name={name}", built.target);
    }
    let kind = if has("type") { args.text("type") } else { None };
    let kind = kind.unwrap_or("application/octet-stream");
    let request = Request {
        method: built.method,
        target: &built.target,
        headers: &[header("Content-Type", header_value(kind)?)],
        body: Some(&content),
        wait: wait(args),
        watch: Watch::No,
        end: None,
    };
    let body = exchange(args, &request)?
        .read()
        .map_err(|e| lost(args.cmd, built.method, e))?;
    print(args, &body)
}

fn header_value(text: &str) -> Result<&str> {
    if text.chars().any(char::is_control) {
        return Err(Failure::usage("a header has a control character"));
    }
    Ok(text)
}

// -------------------------------------------------------------------- model

fn model(args: &Args) -> Result<()> {
    let model = if let Some(model) = args.text("model") {
        model.to_owned()
    } else {
        let built = Built {
            method: "GET",
            target: "/self".to_owned(),
            body: None,
        };
        let facts: Value =
            serde_json::from_slice(&send_json(args, &built, Watch::No)?).unwrap_or(Value::Null);
        let first = if facts.get("allowed_models").is_some() {
            if let Some(problem) = facts.get("model_problem").and_then(Value::as_str) {
                return Err(Failure::new("model_not_allowed", problem));
            }
            facts.pointer("/allowed_models/0")
        } else {
            facts.get("chat_model") // Older apps.
        };
        // The app answers a call with its own error for a spent budget.
        let spent = first.and_then(|m| m.get("problem_code")) == Some(&Value::from("budget_spent"));
        let problem = first.and_then(|m| m.get("problem")).and_then(Value::as_str);
        if let Some(problem) = problem.filter(|_| !spent) {
            return Err(Failure::new("model_not_allowed", problem));
        }
        first
            .and_then(|m| m.get("key"))
            .and_then(Value::as_str)
            .ok_or_else(|| Failure::new("model_not_allowed", "no allowed model: give --model"))?
            .to_owned()
    };
    let claude = model.starts_with("anthropic/");
    let route = args.cmd.routes[usize::from(claude)];
    let (_, path) = route.split_once(' ').unwrap_or_default();
    let mut messages = Vec::new();
    let mut body = Map::new();
    if let Some(system) = args.text("system") {
        if claude {
            body.insert("system".to_owned(), system.into());
        } else {
            messages.push(json!({"role": "system", "content": system}));
        }
    }
    messages.push(json!({"role": "user", "content": args.text("text")}));
    body.insert("model".to_owned(), model.into());
    body.insert("messages".to_owned(), messages.into());
    let most = args.value("max-tokens").cloned();
    if claude {
        body.insert("max_tokens".to_owned(), most.unwrap_or(json!(4096)));
    } else if let Some(most) = most {
        body.insert("max_completion_tokens".to_owned(), most);
    }
    let built = Built {
        method: "POST",
        target: path.to_owned(),
        body: Some(Value::Object(body)),
    };
    let answer = send_json(args, &built, Watch::No)?;
    print(args, &answer)?;
    let json: Value = serde_json::from_slice(&answer).unwrap_or(Value::Null);
    if !args.json
        && matches!(args.cmd.show, Show::Answer)
        && let Some(note) = output::answer_note(&json)
    {
        eprintln!("note: {note}");
    }
    Ok(())
}

// ---------------------------------------------------------------------- api

/// The method and the path of the arguments.
fn target<'a>(args: &'a Args, more: &[&str]) -> Result<(String, &'a str)> {
    let method = args.text("method").unwrap_or_default().to_uppercase();
    let path = args.text("path").unwrap_or_default();
    if !["GET", "POST", "PUT", "PATCH", "DELETE"].contains(&method.as_str())
        && !more.contains(&method.as_str())
    {
        return Err(Failure::usage(format!("{method:?} is not a method")));
    }
    if !path.starts_with('/') || path.chars().any(|c| c.is_control() || c == ' ') {
        return Err(Failure::usage(format!(
            "{path:?} is not a path: start with / and write a space as %20"
        )));
    }
    Ok((method, path))
}

fn api(args: &Args) -> Result<()> {
    let (method, path) = target(args, &["HEAD"])?;
    if path.split('?').next() == Some("/ha/api/websocket") {
        return Err(Failure::usage("the HA WebSocket has commands of its own")
            .next(format!("see: {}", args.cmd.notes)));
    }
    let request = Request {
        method: &method,
        target: path,
        headers: &own_headers(args, args.body.is_some())?,
        body: args.body.as_deref(),
        wait: wait(args),
        watch: Watch::No,
        end: None,
    };
    let mut response = exchange(args, &request)?;
    print_raw(args, &method, &mut response.body)
}

/// The headers of `--header`. A body with no type is JSON.
fn own_headers(args: &Args, has_body: bool) -> Result<Vec<(String, String)>> {
    let mut headers = Vec::new();
    for raw in args.texts("header") {
        let (name, value) = raw
            .split_once(':')
            .ok_or_else(|| Failure::usage(format!("{raw:?} is not 'NAME: VALUE'")))?;
        let good = !name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-');
        // The program frames the request itself.
        let ours = ["content-length", "transfer-encoding", "connection", "host"];
        if !good || ours.contains(&name.to_ascii_lowercase().as_str()) {
            return Err(Failure::usage(format!("{name:?} is not a header to set")));
        }
        headers.push(header(name, header_value(value.trim())?));
    }
    let typed = headers
        .iter()
        .any(|(n, _)| n.eq_ignore_ascii_case("content-type"));
    if has_body && !typed {
        headers.push(header("Content-Type", JSON));
    }
    Ok(headers)
}

/// Print the body as it comes. A last line with no end gets one.
fn print_raw(args: &Args, method: &str, body: &mut Body) -> Result<()> {
    let mut last = b'\n';
    copy(body, |data| {
        last = data.last().copied().unwrap_or(last);
        output::write(data)
    })
    .map_err(|e| lost(args.cmd, method, e))?;
    if last == b'\n' {
        return Ok(());
    }
    output::write(b"\n")
}

/// One request to the `api` port of another agent. The header `Hagent-Peer`
/// tells an answer of the agent from a refusal of the channel.
fn peer_call(args: &Args) -> Result<()> {
    let (method, path) = target(args, &[])?;
    let file = args
        .text("body-file")
        .map(|p| fs::read(p).map_err(|e| Failure::local(format!("{p}: {e}"))))
        .transpose()?;
    if file.is_some() && args.body.is_some() {
        return Err(Failure::usage("--body and --body-file exclude each other"));
    }
    let body = file.as_deref().or(args.body.as_deref());
    let name = |key| http::quote(args.text(key).unwrap_or_default());
    let request = Request {
        method: &method,
        target: &format!("/apis/{}/{}{path}", name("agent"), name("port")),
        headers: &own_headers(args, body.is_some())?,
        body,
        wait: wait(args),
        watch: Watch::No,
        end: None,
    };
    let mut response = send(args, &request)?;
    let status = response.status;
    if response.header("hagent-peer").is_none() {
        return Err(missing(args, response.refusal()));
    }
    if status >= 400 {
        let retry = response.header("retry-after").and_then(seconds);
        print_raw(args, &method, &mut response.body)?;
        return Err(Failure::new("peer_error", format!("HTTP {status}")).wait(retry));
    }
    let place = printable(response.header("location").unwrap_or("no location"));
    match args.text("output") {
        Some(path) => save(&mut response.body, path).map_err(|e| cut(args, &method, e)),
        None => print_raw(args, &method, &mut response.body),
    }?;
    // After the answer: a failure with --json is the only text on stderr.
    if (300..400).contains(&status) {
        eprintln!("note: HTTP {status}: {place}");
    }
    Ok(())
}

/// `lost` for a cut answer, and not for a fault of a local file.
fn cut(args: &Args, method: &str, failure: Failure) -> Failure {
    if failure.exit == 3 {
        lost(args.cmd, method, failure)
    } else {
        failure
    }
}

// ------------------------------------------------------------------- events

/// One server-sent event.
#[derive(Debug, Default, PartialEq, Eq)]
struct Event {
    name: String,
    id: Option<String>,
    data: String,
}

/// The next event. `None` at the end of the stream. A comment line gives
/// nothing.
fn next_event(lines: &mut impl BufRead) -> io::Result<Option<Event>> {
    let mut event = Event::default();
    let mut has_data = false;
    loop {
        let mut raw = Vec::new();
        if lines.read_until(b'\n', &mut raw)? == 0 {
            return Ok(None);
        }
        let line = String::from_utf8_lossy(&raw);
        let line = line.trim_end_matches(['\r', '\n']);
        if line.is_empty() {
            if has_data {
                if event.name.is_empty() {
                    "message".clone_into(&mut event.name);
                }
                return Ok(Some(event));
            }
            event = Event::default();
            continue;
        }
        let (field, value) = line.split_once(':').unwrap_or((line, ""));
        let value = value.strip_prefix(' ').unwrap_or(value);
        match field {
            "event" => value.clone_into(&mut event.name),
            "id" => event.id = Some(value.to_owned()),
            "data" => {
                if has_data {
                    event.data.push('\n');
                }
                has_data = true;
                event.data.push_str(value);
            }
            _ => {}
        }
    }
}

/// `data` as JSON on one line, with its own bytes when it has one line.
pub fn one_line(data: &str) -> String {
    if !data.contains(['\n', '\r']) && serde_json::from_str::<&RawValue>(data).is_ok() {
        return data.to_owned();
    }
    crate::args::json_or_text(data).to_string()
}

fn event_line(event: &Event, json: bool) -> String {
    let data = one_line(&event.data);
    if json {
        let id = event.id.as_ref().map_or(Value::Null, |i| i.as_str().into());
        let name = Value::from(event.name.as_str());
        return format!("{{\"event\":{name},\"id\":{id},\"data\":{data}}}\n");
    }
    format!("{}\t{}\n", printable(&event.name), printable_json(&data))
}

/// The pause before the first new connection. Each later one is two times as long.
const FIRST_PAUSE: Duration = Duration::from_secs(1);
const LAST_PAUSE: Duration = Duration::from_secs(30);
/// The refusals that can pass while the program waits. Each other one is final, for
/// example the one of an agent that the operator turned off.
const PASSING: [&str; 7] = [
    "no_channel",
    "no_answer",
    "timeout",
    "rate_limited",
    "radio_unavailable",
    "unavailable",
    "upstream_error",
];
/// The seq before the first record of a live stream (design-machine section 5.13).
const PLACE: &str = "hagent-radio-seq";
/// The pairs that the minimum interval remembers, as in the app.
const MAX_PAIRS: usize = 20_000;

/// The minimum interval of a pair, over all connections. The app can apply it to one
/// connection only.
#[derive(Default)]
struct Pairs {
    /// The time of the last record of a pair, and the place of the pair in `order`.
    last: HashMap<(String, String), (f64, u64)>,
    order: BTreeMap<u64, (String, String)>,
    next: u64,
}

impl Pairs {
    /// The rule of the app: `min_interval_passes` in `radio_stream.py`.
    fn passes(&mut self, record: &str, interval: f64) -> bool {
        let json: Value = serde_json::from_str(record).unwrap_or(Value::Null);
        let text = |key: &str| json[key].as_str().unwrap_or_default().to_owned();
        let pair = (text("scanner"), text("address"));
        let time = json["time"].as_f64().unwrap_or(0.0);
        if let Some((last, place)) = self.last.get(&pair) {
            if time - last < interval {
                return false;
            }
            self.order.remove(place);
        }
        self.next += 1;
        self.order.insert(self.next, pair.clone());
        self.last.insert(pair, (time, self.next));
        if self.last.len() > MAX_PAIRS
            && let Some((_, oldest)) = self.order.pop_first()
        {
            self.last.remove(&oldest);
        }
        true
    }
}

/// One stream of events, over one or more connections. The caller sees one long
/// stream.
struct Stream<'a> {
    args: &'a Args,
    built: Built,
    /// `--reconnect`.
    again: bool,
    /// `--min-interval`, with `again`.
    interval: Option<f64>,
    pairs: Pairs,
    /// The caller got `live`, or its stream started at the live point.
    is_live: bool,
    /// The name of the events that `--limit` counts.
    counted: &'a str,
    count: f64,
    end: Option<Instant>,
    /// True after the first connection gave a stream.
    is_open: bool,
    /// The ID of the last event. Before it, the place that the app names.
    last: Option<String>,
}

fn events(args: &Args, counted: &str) -> Result<()> {
    let end = args.end()?;
    let (wake, woken) = mpsc::channel();
    signals::listen(move || {
        let _ = wake.send(());
    })
    .map_err(|e| Failure::local(e.to_string()))?;
    let given = |name: &str| args.cmd.args.iter().any(|a| a.name == name) && args.is_on(name);
    let again = given("reconnect");
    let has_place = given("after") || given("since");
    let mut stream = Stream {
        args,
        built: build(args)?,
        again,
        interval: (again && given("min-interval"))
            .then(|| args.number("min-interval"))
            .flatten()
            .filter(|n| *n > 0.0),
        pairs: Pairs::default(),
        is_live: !has_place,
        counted,
        count: 0.0,
        end,
        is_open: false,
        last: None,
    };
    // Only the record stream has a place. Without one, a new connection loses records.
    let needs_place = args.cmd.args.iter().any(|a| a.name == "after") && !has_place;
    let mut pause = FIRST_PAUSE;
    loop {
        let start = Instant::now();
        let Err(failure) = stream.follow() else {
            return Ok(());
        };
        if stream.is_open && signals::signal().is_some() {
            return Ok(());
        }
        let is_lost = needs_place && stream.last.is_none();
        let can_pass = PASSING.contains(&failure.code.as_str());
        if !again || !stream.is_open || is_lost || !can_pass {
            return Err(failure);
        }
        if start.elapsed() >= LAST_PAUSE {
            pause = FIRST_PAUSE;
        }
        let asked = failure.retry_after.as_ref().and_then(|n| {
            let seconds = n.to_string().parse().ok()?;
            Duration::try_from_secs_f64(seconds).ok()
        });
        let mut wait = asked.unwrap_or_default().max(pause);
        if !args.json {
            let reason = printable(&failure.reason);
            eprintln!(
                "note: {reason}. Connecting again in {} s",
                wait.as_secs_f64()
            );
        }
        if let Some(end) = end {
            wait = wait.min(end.saturating_duration_since(Instant::now()));
        }
        let _ = woken.recv_timeout(wait);
        if signals::signal().is_some() || end.is_some_and(|e| Instant::now() >= e) {
            return Ok(());
        }
        pause = (pause * 2).min(LAST_PAUSE);
        if stream.interval.is_some() {
            // From here on, `pairs` has the interval: the app does not know the records
            // of the connection before.
            stream.built.target = without(&stream.built.target, "min_interval");
        }
    }
}

impl Stream<'_> {
    /// False for an event that one long stream would not have.
    fn shows(&mut self, event: &Event) -> bool {
        if !self.again {
            return true;
        }
        if event.name == "live" {
            return !std::mem::replace(&mut self.is_live, true);
        }
        match self.interval {
            Some(interval) if event.name == self.counted => {
                self.pairs.passes(&event.data, interval)
            }
            _ => true,
        }
    }

    /// Print the events of one connection. `Ok` ends the program.
    fn follow(&mut self) -> Result<()> {
        let (args, end) = (self.args, self.end);
        let body = self.built.body.as_ref().map(ToString::to_string);
        let mut headers = vec![header("Accept", "text/event-stream")];
        if body.is_some() {
            headers.push(header("Content-Type", JSON));
            headers.push(header("A2A-Version", "1.0"));
        }
        if let Some(last) = &self.last {
            headers.push(header("Last-Event-ID", last));
        }
        // A message with no answer yet is unknown, so its end is no success.
        let before = end.filter(|_| self.built.method == "GET");
        let request = Request {
            method: self.built.method,
            target: &self.built.target,
            headers: &headers,
            body: body.as_deref().map(str::as_bytes),
            wait: wait(args),
            watch: Watch::Stream,
            end: before,
        };
        let mut response = match exchange(args, &request) {
            Err(err) if before.is_some_and(|e| Instant::now() >= e) && err.code == "timeout" => {
                return Ok(());
            }
            found => found?,
        };
        let kind = response.header("content-type").unwrap_or_default();
        if !kind.starts_with("text/event-stream") {
            // A receiver can answer a stream call with one JSON document.
            let whole = response.read()?;
            return print(args, &whole);
        }
        self.is_open = true;
        if self.last.is_none() {
            self.last = response
                .header(PLACE)
                .filter(|v| is_place(v))
                .map(str::to_owned);
        }
        if let Some(end) = end {
            response.body.set_deadline(end, wait(args));
        }
        let most = args.number("limit");
        let mut reader = BufReader::new(response.body);
        let ended = loop {
            let next = next_event(&mut reader);
            if end.is_some_and(|e| Instant::now() >= e) {
                return Ok(());
            }
            match next {
                Ok(Some(event)) => {
                    if let Some(failure) = stream_error(&event) {
                        return Err(failure);
                    }
                    if self.shows(&event) {
                        output::write(event_line(&event, args.json).as_bytes())?;
                        if event.name == self.counted {
                            self.count += 1.0;
                        }
                    }
                    self.last = place_of(event).or(self.last.take());
                    if most.is_some_and(|m| self.count >= m) {
                        return Ok(());
                    }
                }
                Ok(None) => break None,
                Err(err) => break Some(err),
            }
        };
        if signals::signal().is_some() {
            return Ok(());
        }
        // An A2A stream ends with its task. A radio stream has no end.
        if ended.is_none() && self.built.method == "POST" {
            return Ok(());
        }
        let mut failure = ended.map_or_else(
            || Failure::new("no_answer", "the channel ended the stream"),
            |e| broken(&e),
        );
        if let Some(last) = &self.last {
            failure.reason = format!("{}; the last seq is {last}", failure.reason);
        }
        Err(lost(args.cmd, self.built.method, failure))
    }
}

/// The place of an event in its stream: its ID. `live` has no ID, but its seq says
/// how far the channel read, also when no record passed the filters.
fn place_of(event: Event) -> Option<String> {
    let found = event.id.or_else(|| {
        let json: Value = serde_json::from_str(&event.data).ok()?;
        (event.name == "live").then(|| json["seq"].as_u64().map(|n| n.to_string()))?
    });
    found.filter(|id| is_place(id))
}

/// True for a text that can go into a header.
fn is_place(id: &str) -> bool {
    !id.is_empty() && id.bytes().all(|b| b.is_ascii_graphic())
}

/// `target` without the query key `key`.
fn without(target: &str, key: &str) -> String {
    let Some((path, query)) = target.split_once('?') else {
        return target.to_owned();
    };
    let rest: Vec<&str> = query
        .split('&')
        .filter(|part| part.split('=').next() != Some(key))
        .collect();
    if rest.is_empty() {
        path.to_owned()
    } else {
        format!("{path}?{}", rest.join("&"))
    }
}

fn stream_error(event: &Event) -> Option<Failure> {
    let json: Value = serde_json::from_str(&event.data).ok()?;
    (event.name == "error" || json["error"].is_object())
        .then(|| Failure::refusal(502, event.data.as_bytes(), None))
}

// -------------------------------------------------------------------- draft

enum Input {
    Data(Vec<u8>),
    End,
    Fault(String),
    Stop,
}

/// The whole characters of `raw`. The start of a character that is not whole
/// stays in `raw`.
fn take_text(raw: &mut Vec<u8>) -> String {
    let cut = match std::str::from_utf8(raw) {
        Err(err) if err.error_len().is_none() => err.valid_up_to(),
        // Bytes that are no UTF-8 become U+FFFD. Keep a cut character here
        // too: it has at most 3 bytes.
        Err(_) => {
            let tail = raw.iter().rev().take(3).position(|b| *b >= 0xC0);
            match tail {
                Some(back) if std::str::from_utf8(&raw[raw.len() - back - 1..]).is_err() => {
                    raw.len() - back - 1
                }
                _ => raw.len(),
            }
        }
        Ok(_) => raw.len(),
    };
    let rest = raw.split_off(cut);
    let text = String::from_utf8_lossy(raw).into_owned();
    *raw = rest;
    text
}

struct Draft<'a> {
    args: &'a Args,
    /// The first body: the fields that belong to the start.
    first: Map<String, Value>,
    /// The fields that belong to the end: the title, the pin, the notice.
    last: Map<String, Value>,
    id: Option<String>,
    message: Vec<u8>,
}

impl Draft<'_> {
    fn send(
        &mut self,
        method: &'static str,
        target: String,
        body: Map<String, Value>,
    ) -> Result<()> {
        let built = Built {
            method,
            target,
            body: Some(Value::Object(body)),
        };
        self.message = send_json(self.args, &built, Watch::No)?;
        Ok(())
    }

    fn post(&mut self, text: &str, whole: bool) -> Result<()> {
        let mut body = self.first.clone();
        body.insert("text".to_owned(), text.into());
        if whole {
            body.extend(self.last.clone());
        } else {
            body.insert("draft".to_owned(), true.into());
        }
        self.send("POST", "/messages".to_owned(), body)?;
        let json: Value = serde_json::from_slice(&self.message).unwrap_or(Value::Null);
        let id = json["id"].as_str().map(str::to_owned);
        self.id = Some(id.ok_or_else(|| Failure::new("no_answer", "the message has no ID"))?);
        Ok(())
    }

    fn patch(&mut self, text: &str, end: Option<Map<String, Value>>) -> Result<()> {
        let id = self.id.clone().unwrap_or_default();
        let mut body = Map::new();
        body.insert("append".to_owned(), text.into());
        if let Some(fields) = end {
            body.insert("final".to_owned(), true.into());
            body.extend(fields);
        }
        self.send("PATCH", format!("/messages/{}", http::quote(&id)), body)
    }

    /// Send new text. An empty text only keeps the draft open.
    fn grow(&mut self, text: &str) -> Result<()> {
        if self.id.is_none() {
            return self.post(text, false);
        }
        self.patch(text, None).map_err(|e| self.end(e))
    }

    /// End the draft after a refusal, with the text that it has. After a lost
    /// answer the program sends nothing more: the channel can have the text.
    fn end(&mut self, failure: Failure) -> Failure {
        if failure.exit < 4 {
            return failure;
        }
        let id = self.id.clone().unwrap_or_default();
        let ended = self.patch("", Some(Map::new())).is_ok();
        let state = if ended { "final" } else { "still a draft" };
        let reason = format!(
            "{}. The message {id} is {state}, without the last part or its title, pin and notice",
            failure.reason
        );
        Failure { reason, ..failure }
    }
}

/// The time to the next change of the draft.
fn pause_of(quiet: bool) -> Duration {
    if quiet { DRAFT_ALIVE } else { DRAFT_STEP }
}

/// Add as much of the next piece as fits, and report whether any text was lost.
fn keep_text(pending: &mut String, remaining: &mut usize, text: &str) -> bool {
    if let Some((cut, _)) = text.char_indices().nth(*remaining) {
        pending.push_str(&text[..cut]);
        *remaining = 0;
        return true;
    }
    pending.push_str(text);
    *remaining -= text.chars().count();
    false
}

/// Send stdin in pieces, until its end.
fn read_input(sender: &mpsc::SyncSender<Input>) {
    let mut stdin = io::stdin().lock();
    let mut buf = vec![0; 16 * 1024];
    loop {
        let found = match stdin.read(&mut buf) {
            Ok(0) => Input::End,
            Ok(count) => Input::Data(buf[..count].to_vec()),
            Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
            Err(err) => Input::Fault(err.to_string()),
        };
        let more = matches!(found, Input::Data(_));
        if sender.send(found).is_err() || !more {
            return;
        }
    }
}

/// The fields that the app takes only in a final message.
const FINAL_FIELDS: [&str; 7] = [
    "title",
    "pin",
    "notify",
    "to",
    "choices",
    "expires_at",
    "inbox",
];

fn draft(args: &Args) -> Result<()> {
    not_a_terminal()?;
    let mut first = build(args)?
        .body
        .and_then(|b| b.as_object().cloned())
        .unwrap_or_default();
    let last = FINAL_FIELDS
        .iter()
        .filter_map(|k| first.remove(*k).map(|v| ((*k).to_owned(), v)))
        .collect();
    let mut draft = Draft {
        args,
        first,
        last,
        id: None,
        message: Vec::new(),
    };
    let (sender, input) = mpsc::sync_channel(16);
    let stop = sender.clone();
    signals::listen(move || {
        let _ = stop.send(Input::Stop);
    })
    .map_err(|e| Failure::local(e.to_string()))?;
    thread::spawn(move || read_input(&sender));
    let mut raw = Vec::new();
    let mut pending = String::new();
    let mut remaining = MAX_MESSAGE_TEXT;
    let mut truncated = false;
    let mut sent = Instant::now();
    let mut fault = None;
    let is_cut = loop {
        let quiet = pending.is_empty() && raw.is_empty();
        let found = input.recv_timeout(pause_of(quiet).saturating_sub(sent.elapsed()));
        // A signal does not wait for the input that is in the queue.
        if signals::signal().is_some() {
            break true;
        }
        match found {
            Ok(Input::Data(data)) if !truncated => {
                // The first text of a quiet draft waits for one step too.
                if quiet {
                    let half = Instant::now().checked_sub(DRAFT_STEP / 2);
                    sent = sent.max(half.unwrap_or(sent));
                }
                raw.extend(data);
                truncated = keep_text(&mut pending, &mut remaining, &take_text(&mut raw));
                if truncated {
                    raw.clear();
                }
            }
            Ok(Input::End) | Err(RecvTimeoutError::Disconnected) => break false,
            Ok(Input::Stop) => break true,
            Ok(Input::Fault(text)) => {
                fault = Some(text);
                break true;
            }
            // After the limit, the program only reads on, so that the producer can end.
            Ok(Input::Data(_)) | Err(RecvTimeoutError::Timeout) => {}
        }
        // Also when the input never pauses.
        if sent.elapsed() >= pause_of(pending.is_empty() && raw.is_empty()) {
            if !pending.is_empty() || draft.id.is_some() {
                draft.grow(&pending)?;
                pending.clear();
            }
            sent = Instant::now();
        }
    };
    truncated |= keep_text(&mut pending, &mut remaining, &String::from_utf8_lossy(&raw));
    // A text that somebody cut off gets no pin and no notice.
    let fields = if is_cut {
        Map::new()
    } else {
        draft.last.clone()
    };
    if draft.id.is_some() {
        draft
            .patch(&pending, Some(fields))
            .map_err(|e| draft.end(e))?;
    } else if !pending.is_empty() {
        if is_cut {
            draft.last = Map::new();
        }
        draft.post(&pending, true)?;
    } else if !is_cut {
        return Err(Failure::usage("stdin is empty: there is no text to send"));
    }
    if let Some(fault) = fault {
        return Err(Failure::local(format!("stdin: {fault}")));
    }
    let Some(id) = &draft.id else {
        return Ok(());
    };
    if truncated && !is_cut {
        let reason =
            format!("the message {id} is final with its first {MAX_MESSAGE_TEXT} characters");
        return Err(Failure::new("too_large", reason).next(format!("hagent-cli message get {id}")));
    }
    print(args, &draft.message)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cut_character_waits_for_its_rest() {
        let whole = "aé€😀z".as_bytes();
        for cut in 0..whole.len() {
            let mut raw = whole[..cut].to_vec();
            let mut text = take_text(&mut raw);
            raw.extend(&whole[cut..]);
            text.push_str(&take_text(&mut raw));
            assert_eq!((text.as_str(), raw.len()), ("aé€😀z", 0), "{cut}");
        }
        let mut raw = b"a\xFFb\xE2\x82".to_vec();
        assert_eq!(take_text(&mut raw), "a\u{FFFD}b");
        assert_eq!(raw, b"\xE2\x82");
        let mut raw = b"\xFF\xFF".to_vec();
        assert_ne!(take_text(&mut raw), "");
    }

    #[test]
    fn a_pair_passes_again_after_the_interval() {
        let row = |scanner: usize, time: f64| {
            format!(r#"{{"scanner":"{scanner}","address":"AA","time":{time}}}"#)
        };
        let mut pairs = Pairs::default();
        let mut passes = |scanner, time| pairs.passes(&row(scanner, time), 60.0);
        assert!(passes(0, 1000.5) && passes(1, 1000.5));
        assert!(!passes(0, 1060.4) && !passes(0, 900.0));
        assert!(passes(0, 1060.5) && !passes(0, 1061.0));
        // The oldest pair goes first: now that is pair 1, not pair 0.
        assert!((2..=MAX_PAIRS).all(|n| passes(n, 1061.0)));
        assert!(!passes(0, 1061.0) && passes(1, 1001.0));
        assert_eq!(pairs.last.len(), MAX_PAIRS);
        assert_eq!(pairs.order.len(), MAX_PAIRS);
    }

    #[test]
    fn a_query_without_one_key() {
        for (target, want) in [
            ("/s?a=1&min_interval=5&b=2", "/s?a=1&b=2"),
            ("/s?min_interval=5", "/s"),
            ("/s?x=min_interval", "/s?x=min_interval"),
            ("/s", "/s"),
        ] {
            assert_eq!(without(target, "min_interval"), want);
        }
    }

    #[test]
    fn events_of_a_stream() {
        let mut lines = &b": beat\n\nevent: record\nid: 7\ndata: {\"a\":\ndata: 1.50}\n\n\
                           data: x\r\n\r\nevent: cut\ndata: 1\n"[..];
        let mut next = || next_event(&mut lines).unwrap();
        let first = next().unwrap();
        assert_eq!(
            (first.name.as_str(), first.id.as_deref()),
            ("record", Some("7"))
        );
        assert_eq!(
            event_line(&first, true),
            "{\"event\":\"record\",\"id\":\"7\",\"data\":{\"a\":1.50}}\n"
        );
        assert_eq!(event_line(&first, false), "record\t{\"a\":1.50}\n");
        assert_eq!(next().unwrap().name, "message");
        assert_eq!(next(), None);
    }
}
