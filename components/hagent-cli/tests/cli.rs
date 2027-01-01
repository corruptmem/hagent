//! The program against a fake channel: a UNIX socket that records each
//! request and sends the bytes of the test.

use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::process::{Child, Command, Output, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::mpsc::{Receiver, channel};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

static NEXT: AtomicU32 = AtomicU32::new(0);
const LONG: Duration = Duration::from_secs(20);

#[derive(Debug)]
struct Seen {
    line: String,
    head: String,
    body: Vec<u8>,
}

impl Seen {
    fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap()
    }
}

struct Fake {
    folder: PathBuf,
    seen: Receiver<Seen>,
}

impl Drop for Fake {
    fn drop(&mut self) {
        let _ = fs::remove_file(self.folder.join("a.sock"));
        let _ = fs::remove_dir(&self.folder);
    }
}

fn read_request(stream: &UnixStream) -> Option<Seen> {
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader.read_line(&mut line).ok().filter(|n| *n > 0)?;
    let mut head = String::new();
    while !head.ends_with("\r\n\r\n") && head != "\r\n" {
        reader.read_line(&mut head).ok().filter(|n| *n > 0)?;
    }
    let length = head
        .lines()
        .find_map(|l| l.strip_prefix("Content-Length: "))
        .map_or(0, |n| n.parse().unwrap());
    let mut body = vec![0; length];
    reader.read_exact(&mut body).ok()?;
    let line = line.trim_end().trim_end_matches(" HTTP/1.1").to_owned();
    Some(Seen { line, head, body })
}

/// Answer connection number n with `answer(n, request, stream)`.
fn fake(answer: impl Fn(usize, &Seen, UnixStream) + Send + 'static) -> Fake {
    let number = NEXT.fetch_add(1, Ordering::SeqCst);
    let folder = std::env::temp_dir().join(format!("hagent-cli-{}-{number}", std::process::id()));
    fs::create_dir_all(&folder).unwrap();
    let listener = UnixListener::bind(folder.join("a.sock")).unwrap();
    let (sender, seen) = channel();
    thread::spawn(move || {
        for (count, stream) in listener.incoming().enumerate() {
            let stream = stream.unwrap();
            let Some(request) = read_request(&stream) else {
                continue;
            };
            answer(count, &request, stream);
            if sender.send(request).is_err() {
                return;
            }
        }
    });
    Fake { folder, seen }
}

fn reply(status: u16, kind: &str, body: &str) -> String {
    format!(
        "HTTP/1.1 {status} X\r\nContent-Type: {kind}\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    )
}

/// A channel that gives each request the same JSON answer.
fn fixed(status: u16, body: &str) -> Fake {
    let text = reply(status, "application/json", body);
    fake(move |_, _, mut stream| {
        let _ = stream.write_all(text.as_bytes());
    })
}

impl Fake {
    fn start(&self, args: &[&str]) -> Child {
        Command::new(env!("CARGO_BIN_EXE_hagent-cli"))
            .args(args)
            .env_clear()
            .env("HAGENT_SOCKET", self.folder.join("a.sock"))
            // A proxy that would fail each request.
            .env("HTTP_PROXY", "http://127.0.0.1:1")
            .env("TRACEPARENT", "00-aa-bb-01")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap()
    }

    fn run(&self, args: &[&str], input: &[u8]) -> Done {
        let mut child = self.start(args);
        let _ = child.stdin.take().unwrap().write_all(input);
        done(child)
    }

    fn next(&self) -> Seen {
        self.seen.recv_timeout(LONG).unwrap()
    }

    fn is_quiet(&self) -> bool {
        self.seen.recv_timeout(Duration::from_millis(100)).is_err()
    }
}

struct Done {
    code: i32,
    out: String,
    err: String,
}

/// True when the program closes the connection. False when it still waits
/// after a time that is far above each limit of these tests.
fn is_left(mut stream: &UnixStream) -> bool {
    stream.set_read_timeout(Some(LONG)).unwrap();
    matches!(stream.read(&mut [0; 1]), Ok(0))
}

fn done(child: Child) -> Done {
    let Output {
        status,
        stdout,
        stderr,
    } = child.wait_with_output().unwrap();
    Done {
        code: status.code().unwrap_or(-1),
        out: String::from_utf8(stdout).unwrap(),
        err: String::from_utf8(stderr).unwrap(),
    }
}

fn signal(child: &Child, name: &str) {
    let status = Command::new("kill")
        .args([name, &child.id().to_string()])
        .status();
    assert!(status.unwrap().success());
}

fn wait_for(mut ready: impl FnMut() -> bool) {
    let start = Instant::now();
    while !ready() {
        assert!(start.elapsed() < LONG, "no change in time");
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn text_and_exact_json() {
    let body = r#"{"id": "post-1",  "state":"final","n":1.50}"#;
    let channel = fixed(201, body);
    let found = channel.run(&["message", "post", "-", "--title", "T"], b"Hello\n");
    assert_eq!((found.code, found.err.as_str()), (0, ""));
    assert_eq!(found.out, "id: post-1\nstate: final\nn: 1.50\n");
    let seen = channel.next();
    assert_eq!(seen.line, "POST /messages");
    assert_eq!(seen.json(), json!({"text": "Hello\n", "title": "T"}));
    assert!(seen.head.contains("traceparent: 00-aa-bb-01\r\n"));
    let found = channel.run(&["message", "post", "x", "--json"], b"");
    assert_eq!(found.out, format!("{body}\n"));
}

#[test]
fn an_answer_with_no_body() {
    let channel = fake(|_, _, mut stream| {
        stream
            .write_all(b"HTTP/1.1 204 No Content\r\n\r\n")
            .unwrap();
    });
    let found = channel.run(&["pin", "remove", "post-1"], b"");
    assert_eq!((found.code, found.out.as_str()), (0, "done\n"));
    let found = channel.run(&["pin", "remove", "post-1", "--json"], b"");
    assert_eq!((found.code, found.out.as_str()), (0, ""));
}

#[test]
fn a_refusal_goes_to_stderr() {
    let channel = fixed(
        429,
        r#"{"error":{"code":"rate_limited","message":"too fast","retry_after":60}}"#,
    );
    let found = channel.run(&["message", "post", "x"], b"");
    assert_eq!((found.code, found.out.as_str()), (8, ""));
    let mut lines = found.err.lines();
    assert_eq!(lines.next(), Some("error: rate_limited: too fast"));
    assert!(lines.next().unwrap().starts_with("next: wait 60 s; "));
}

#[test]
fn a_usage_fault_sends_nothing() {
    let channel = fixed(200, "{}");
    for args in [
        &["message", "pots"][..],
        &["message", "post"],
        &["output", "set-values"],
        &["agent", "send", "b4"],
        &["ha", "call-service", "light"],
        &["ha", "send-commands", "{"],
        &["api", "GET", "/ha/api/websocket"],
        &["api", "GET", "/self", "--header", "X: a\r\nY: b"],
        &["pin", "remove", ".."],
        &["message", "stream"],
        &["model", "decide", "x", "--model", "openai/m"],
        &["model", "decide", "x", "--question", "{}"],
        &["radio", "stream-records", "--for", "1e19"],
        &["message", "ask", "x", "--title", "T", "--expires-at", "59s"],
        &["ha", "send-commands", r#"{"type":"ping"}"#, "--for", "1e19"],
    ] {
        let found = channel.run(args, b"");
        assert_eq!((found.code, found.out.as_str()), (2, ""), "{args:?}");
        assert!(found.err.contains("\nnext: "), "{args:?}: {}", found.err);
    }
    assert!(channel.is_quiet());
}

#[test]
fn a_cut_call_is_unknown_and_is_not_sent_again() {
    let channel = fake(|_, _, _| ());
    for args in [
        &["message", "post", "x"][..],
        &["message", "ask", "x", "--title", "T", "--choice", "Yes"],
        &["agent", "send", "b4", "x"],
        &["model", "ask", "x", "--model", "openai/m"],
        &[
            "model",
            "decide",
            "x",
            "--model",
            "openai/m",
            "--question",
            "{}",
        ],
        &["ha", "call-service", "light.turn_on", "--entity", "light.a"],
    ] {
        let found = channel.run(args, b"");
        assert_eq!(found.code, 3, "{args:?}: {}", found.err);
        assert!(found.err.contains("The result is unknown"), "{args:?}");
        assert!(found.err.contains("do not send it again"), "{args:?}");
        channel.next();
        assert!(channel.is_quiet(), "{args:?} went out two times");
    }
    let found = channel.run(&["self", "get"], b"");
    assert_eq!(found.code, 3);
    assert!(!found.err.contains("unknown"));
}

#[test]
fn no_channel_and_no_answer_in_time() {
    // The connection stays open until the program closes it.
    let channel = fake(|_, _, stream| {
        thread::spawn(move || is_left(&stream));
    });
    let found = channel.run(&["self", "get", "--timeout", "0.2"], b"");
    assert_eq!(found.code, 3);
    assert!(found.err.starts_with("error: timeout: "), "{}", found.err);
    let found = Command::new(env!("CARGO_BIN_EXE_hagent-cli"))
        .args(["self", "get"])
        .env("HAGENT_SOCKET", "/no/such.sock")
        .env("HAGENT_URL", "http://127.0.0.1:1")
        .output()
        .unwrap();
    assert_eq!(found.status.code(), Some(3));
    assert!(String::from_utf8_lossy(&found.stderr).starts_with("error: no_channel: "));
}

#[test]
fn an_ack_of_a_bad_item_fails() {
    let channel = fixed(200, r#"{"acked":[],"refused":[],"not_found":["inbox-9"]}"#);
    let found = channel.run(&["inbox", "ack", "inbox-9"], b"");
    assert_eq!(found.code, 5, "{}", found.err);
    assert_eq!(channel.next().json(), json!({"ids": ["inbox-9"]}));
}

#[test]
fn a_signal_ends_a_quiet_inbox_read() {
    let channel = fake(|_, _, stream| {
        // Hold the connection open with no answer.
        thread::spawn(move || {
            let mut stream = stream;
            let _ = stream.read(&mut [0; 1]);
        });
    });
    for (name, code) in [("-INT", 130), ("-TERM", 143)] {
        let child = channel.start(&["inbox", "read", "--wait", "300"]);
        assert_eq!(channel.next().line, "GET /inbox?wait=300");
        signal(&child, name);
        let found = done(child);
        assert_eq!((found.code, found.out.as_str()), (code, ""));
    }
}

const STREAM: &str = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n";

#[test]
fn a_stream_prints_events_and_a_signal_ends_it_with_0() {
    let channel = fake(|_, _, mut stream| {
        stream.write_all(STREAM.as_bytes()).unwrap();
        stream
            .write_all(b": beat\n\nevent: record\nid: 4\ndata: {\"seq\":4}\n\n")
            .unwrap();
        thread::spawn(move || {
            let _ = stream.read(&mut [0; 1]);
        });
    });
    for name in ["-INT", "-TERM"] {
        let mut child = channel.start(&["radio", "stream-records", "--json"]);
        let mut line = String::new();
        let out = child.stdout.take().unwrap();
        BufReader::new(out).read_line(&mut line).unwrap();
        assert_eq!(
            line,
            "{\"event\":\"record\",\"id\":\"4\",\"data\":{\"seq\":4}}\n"
        );
        signal(&child, name);
        let found = done(child);
        assert_eq!((found.code, found.err.as_str()), (0, ""), "{name}");
    }
    let found = channel.run(&["radio", "stream-records", "--limit", "1"], b"");
    assert_eq!(
        (found.code, found.out.as_str()),
        (0, "record\t{\"seq\":4}\n")
    );
    let found = channel.run(&["radio", "stream-records", "--for", "0.3"], b"");
    assert_eq!(found.code, 0, "{}", found.err);
}

#[test]
fn a_quiet_stream_ends_while_heartbeats_continue() {
    // The heartbeats go on until the program leaves, or for 30 s.
    let (left, has_left) = channel();
    let channel = fake(move |_, _, mut stream| {
        stream.write_all(STREAM.as_bytes()).unwrap();
        let is_left = (0..100).any(|_| {
            thread::sleep(Duration::from_millis(300));
            stream.write_all(b": ping\n\n").is_err()
        });
        left.send(is_left).unwrap();
    });
    let start = Instant::now();
    let found = channel.run(&["radio", "stream-records", "--for", "2"], b"");
    assert_eq!(
        (found.code, found.out.as_str(), found.err.as_str()),
        (0, "", "")
    );
    // A slow machine only adds time, and the program left before the last heartbeat.
    assert!(start.elapsed() >= Duration::from_millis(1900));
    assert!(has_left.recv().unwrap(), "the stream ended first");
}

#[test]
fn a_stream_ends_in_time_before_its_headers() {
    // The server answers only after the program leaves.
    let (left, has_left) = channel();
    let late = fake(move |_, _, mut stream| {
        left.send(is_left(&stream)).unwrap();
        let _ = stream.write_all(STREAM.as_bytes());
    });
    let found = late.run(&["radio", "stream-records", "--for", "1"], b"");
    assert_eq!((found.code, found.err.as_str()), (0, ""));
    assert!(has_left.recv().unwrap(), "the program waited for headers");

    // The server starts a refusal before the end, and finishes it after the end. A slow
    // machine has 5 s for the start.
    let refused = fake(|_, _, mut stream| {
        let whole = reply(
            404,
            "application/json",
            r#"{"error":{"code":"not_found","message":"no radio"}}"#,
        );
        let (head, body) = whole.split_at(whole.find("\r\n\r\n").unwrap() + 4);
        stream.write_all(head.as_bytes()).unwrap();
        thread::sleep(Duration::from_millis(5500));
        let _ = stream.write_all(body.as_bytes());
    });
    let found = refused.run(&["radio", "stream-records", "--for", "5"], b"");
    assert!(
        found.err.starts_with("error: not_found: no radio"),
        "{}",
        found.err
    );
    assert_ne!(found.code, 0);
}

#[test]
fn a_draft_keeps_each_field_of_the_final_message_for_its_end() {
    let channel = drafts(None);
    let body = r#"{"to":["a1"],"choices":[{"id":"y","label":"Y"},{"id":"n","label":"N"}],
        "expires_at":"2027-01-01T00:00:00Z","inbox":"box","in_reply_to":"inbox-1"}"#;
    let line = [
        "message", "stream", "--title", "T", "--notify", "normal", "--body", body,
    ];
    let mut child = channel.start(&line);
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(b"one").unwrap();
    let first = channel.next().json();
    assert_eq!(first["in_reply_to"], "inbox-1");
    let last = ["title", "notify", "to", "choices", "expires_at", "inbox"];
    for name in last {
        assert!(first.get(name).is_none(), "{name}: {first}");
    }
    drop(stdin);
    assert_eq!(done(child).code, 0);
    let mut end = channel.next().json();
    while end.get("final").is_none() {
        end = channel.next().json();
    }
    for name in last {
        assert!(end.get(name).is_some(), "{name}: {end}");
    }
}

#[test]
fn message_stream_help_gives_the_text_limit() {
    let channel = drafts(None);
    let found = channel.run(&["message", "stream", "--help"], b"");
    assert!(found.out.contains("64000 characters"), "{}", found.out);
}

#[test]
fn a_cut_stream_names_the_last_record() {
    let channel = fake(|_, _, mut stream| {
        stream.write_all(STREAM.as_bytes()).unwrap();
        stream
            .write_all(b"event: record\nid: 4\ndata: {}\n\nevent: record\n")
            .unwrap();
    });
    let found = channel.run(&["radio", "stream-records"], b"");
    assert_eq!(found.code, 3);
    assert!(found.err.contains("the last seq is 4"), "{}", found.err);
    assert!(found.err.contains("--after"), "{}", found.err);
}

/// A channel for a draft: it records the texts and answers as the app.
fn drafts(refuse: Option<&'static str>) -> Fake {
    fake(move |count, seen, mut stream| {
        let whole = String::from_utf8_lossy(&seen.body).into_owned();
        let text = if refuse.is_some_and(|r| whole.contains(r)) {
            reply(
                413,
                "application/json",
                r#"{"error":{"code":"too_large","message":"long"}}"#,
            )
        } else {
            let state = if whole.contains("\"final\":true") {
                "final"
            } else {
                "draft"
            };
            let body = format!(r#"{{"id":"post-1","state":"{state}","n":{count}}}"#);
            reply(200, "application/json", &body)
        };
        stream.write_all(text.as_bytes()).unwrap();
    })
}

#[test]
fn a_draft_grows_and_ends() {
    let channel = drafts(None);
    let mut child = channel.start(&["message", "stream", "--title", "T"]);
    let mut stdin = child.stdin.take().unwrap();
    // A character in two parts.
    stdin.write_all(b"one \xC3").unwrap();
    let first = channel.next();
    assert_eq!(first.line, "POST /messages");
    assert_eq!(first.json(), json!({"text": "one ", "draft": true}));
    stdin.write_all(b"\xA9").unwrap();
    let second = channel.next();
    assert_eq!(second.line, "PATCH /messages/post-1");
    assert_eq!(second.json(), json!({"append": "é"}));
    stdin.write_all(b" two").unwrap();
    drop(stdin);
    let found = done(child);
    assert_eq!(found.code, 0, "{}", found.err);
    assert!(found.out.contains("state: final"));
    let last = channel.next().json();
    assert_eq!(last, json!({"append": " two", "final": true, "title": "T"}));
}

#[test]
fn a_short_text_is_one_message_and_a_signal_ends_a_draft() {
    let channel = drafts(None);
    let found = channel.run(&["message", "stream", "--title", "T"], b"all");
    assert_eq!(found.code, 0, "{}", found.err);
    assert_eq!(channel.next().json(), json!({"text": "all", "title": "T"}));
    let mut child = channel.start(&["message", "stream", "--title", "T"]);
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(b"half").unwrap();
    channel.next();
    signal(&child, "-TERM");
    let last = channel.next().json();
    assert_eq!(last, json!({"append": "", "final": true}));
    assert_eq!(done(child).code, 0);
}

#[test]
fn a_refused_part_ends_the_draft() {
    let channel = drafts(Some("big"));
    let mut child = channel.start(&["message", "stream"]);
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(b"ok").unwrap();
    channel.next();
    stdin.write_all(b"big").unwrap();
    channel.next();
    assert_eq!(channel.next().json(), json!({"append": "", "final": true}));
    let found = done(child);
    assert_eq!(found.code, 4, "{}", found.err);
    assert!(found.err.contains("post-1 is final"), "{}", found.err);
}

#[test]
fn a_refused_end_of_a_draft_fails_and_closes_it() {
    let channel = drafts(Some("big"));
    let mut child = channel.start(&["message", "stream", "--title", "T"]);
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(b"ok").unwrap();
    channel.next();
    stdin.write_all(b"big").unwrap();
    drop(stdin);
    assert_eq!(channel.next().json()["title"], "T");
    // The second end has no field that the channel can refuse again.
    assert_eq!(channel.next().json(), json!({"append": "", "final": true}));
    let found = done(child);
    assert_eq!((found.code, found.out.as_str()), (4, ""));
    assert!(found.err.starts_with("error: too_large: "), "{}", found.err);
    assert!(found.err.contains("post-1 is final"), "{}", found.err);
}

#[test]
fn a_cut_end_of_a_draft_is_unknown_and_is_not_sent_again() {
    let channel = fake(|count, _, mut stream| {
        if count == 0 {
            let text = reply(201, "application/json", r#"{"id":"post-1"}"#);
            stream.write_all(text.as_bytes()).unwrap();
        }
    });
    let mut child = channel.start(&["message", "stream"]);
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(b"ok").unwrap();
    channel.next();
    stdin.write_all(b"end").unwrap();
    drop(stdin);
    channel.next();
    let found = done(child);
    assert_eq!((found.code, found.out.as_str()), (3, ""));
    assert!(found.err.contains("The result is unknown"), "{}", found.err);
    assert!(channel.is_quiet());
}

#[test]
fn a_draft_grows_while_the_input_never_pauses() {
    let channel = drafts(None);
    let mut child = channel.start(&["message", "stream"]);
    let mut stdin = child.stdin.take().unwrap();
    let writer = thread::spawn(move || {
        while stdin.write_all(b"x").is_ok() {
            thread::sleep(Duration::from_millis(1));
        }
    });
    assert_eq!(channel.next().line, "POST /messages");
    assert_eq!(channel.next().line, "PATCH /messages/post-1");
    signal(&child, "-INT");
    assert_eq!(done(child).code, 0);
    writer.join().unwrap();
}

#[test]
fn an_inbox_read_times_out_one_time() {
    let timeout = Duration::from_secs(1);
    let channel = fake(move |_, _, mut stream| {
        thread::spawn(move || {
            // A client with the requested timeout closes before this answer.
            stream.set_read_timeout(Some(10 * timeout)).unwrap();
            if stream.read(&mut [0; 1]).is_err() {
                let answer = reply(200, "application/json", "[]");
                let _ = stream.write_all(answer.as_bytes());
            }
        });
    });
    let seconds = timeout.as_secs().to_string();
    let mut child = channel.start(&["inbox", "read", "--timeout", &seconds]);
    drop(child.stdin.take());
    assert_eq!(channel.next().line, "GET /inbox");
    wait_for(|| child.try_wait().unwrap().is_some());
    let found = done(child);
    assert!(found.err.starts_with("error: timeout: "), "{}", found.err);
    assert!(channel.is_quiet());
}

#[test]
fn files_go_through_as_bytes() {
    let channel = fake(|_, seen, mut stream| {
        let text = if seen.line.starts_with("POST") {
            reply(201, "application/json", r#"{"id":"file-1"}"#)
        } else if seen.line.contains("cut") {
            "HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nabc".to_owned()
        } else {
            reply(200, "image/png", "\u{1}\u{2}raw")
        };
        stream.write_all(text.as_bytes()).unwrap();
    });
    let line = [
        "file",
        "upload",
        "-",
        "--name",
        "a b.png",
        "--type",
        "image/png",
    ];
    let found = channel.run(&line, b"\xFF\x00x");
    assert_eq!((found.code, found.out.as_str()), (0, "id: file-1\n"));
    let seen = channel.next();
    assert_eq!(seen.line, "POST /files?name=a%20b.png");
    assert_eq!(seen.body, b"\xFF\x00x");
    assert!(seen.head.contains("Content-Type: image/png\r\n"));
    let path = channel.folder.join("out");
    let target = path.to_str().unwrap();
    let found = channel.run(&["file", "get", "cut", "--output", target], b"");
    assert_eq!(found.code, 3);
    assert_eq!(fs::read_dir(&channel.folder).unwrap().count(), 1);
    let found = channel.run(&["file", "get", "file-1", "--output", target], b"");
    assert_eq!(found.code, 0, "{}", found.err);
    assert_eq!(fs::read(&path).unwrap(), b"\x01\x02raw");
    fs::remove_file(&path).unwrap();
}

#[test]
fn model_ask_uses_the_first_offer_and_honours_a_block() {
    let channel = fake(|_, seen, mut stream| {
        let body = if seen.line == "GET /self" {
            r#"{"allowed_models":[{"key":"openai/new"}],"chat_model":{"key":"old/m"}}"#
        } else {
            r#"{"choices":[{"message":{"content":"Hi"}}]}"#
        };
        stream
            .write_all(reply(200, "application/json", body).as_bytes())
            .unwrap();
    });
    let args = ["model", "ask", "x"];
    assert_eq!(channel.run(&args, b"").code, 0);
    channel.next();
    assert_eq!(channel.next().json()["model"], "openai/new");
    let blocked = fixed(
        200,
        r#"{"allowed_models":[{"key":"a/b","problem":"no key"},{"key":"a/c"}]}"#,
    );
    let failure = blocked.run(&args, b"");
    assert_eq!(failure.code, 6);
    assert!(failure.err.contains("no key"));
}

#[test]
fn a_spent_budget_does_not_block_the_first_model() {
    let channel = fake(|_, seen, mut stream| {
        let (status, body) = if seen.line == "GET /self" {
            (
                200,
                r#"{"allowed_models":[{"key":"a/b","problem":"spent","problem_code":"budget_spent"}]}"#,
            )
        } else {
            (
                402,
                r#"{"error":{"message":"daily budget of the agent","code":"budget_spent"}}"#,
            )
        };
        stream
            .write_all(reply(status, "application/json", body).as_bytes())
            .unwrap();
    });
    let failure = channel.run(&["model", "ask", "x"], b"");
    assert!(failure.err.contains("budget_spent"), "{}", failure.err);
}

#[test]
fn a_model_answer_is_the_text() {
    let channel = fake(|_, seen, mut stream| {
        let body = match seen.line.as_str() {
            "GET /self" => r#"{"chat_model":{"key":"openai/m"}}"#,
            "POST /llm/openai/v1/chat/completions" => {
                r#"{"choices":[{"message":{"content":"Hi"},"finish_reason":"length"}]}"#
            }
            _ => r#"{"content":[{"type":"text","text":"Yo"}],"stop_reason":"end_turn"}"#,
        };
        let text = reply(200, "application/json", body);
        stream.write_all(text.as_bytes()).unwrap();
    });
    let found = channel.run(&["model", "ask", "x", "--max-tokens", "5"], b"");
    assert_eq!((found.code, found.out.as_str()), (0, "Hi\n"));
    assert!(found.err.starts_with("note: "));
    channel.next();
    let body = channel.next().json();
    assert_eq!(body["model"], "openai/m");
    assert_eq!(body["max_completion_tokens"], 5);
    let line = [
        "model",
        "ask",
        "x",
        "--model",
        "anthropic/c",
        "--system",
        "s",
    ];
    let found = channel.run(&line, b"");
    assert_eq!((found.out.as_str(), found.err.as_str()), ("Yo\n", ""));
    let seen = channel.next();
    assert_eq!(seen.line, "POST /llm/anthropic/v1/messages");
    assert_eq!(seen.json()["system"], "s");
    assert_eq!(seen.json()["max_tokens"], 4096);
}

#[test]
fn a_text_output_has_no_control_characters() {
    // JSON allows DEL and the C1 characters with no escape.
    let data = "{\"name\":\"a\u{9b}2J\u{7f}\"}";
    let stream = format!("{STREAM}event: record\ndata: {data}\n\n");
    let channel = fake(move |_, _, mut s| s.write_all(stream.as_bytes()).unwrap());
    let line = ["radio", "stream-records", "--limit", "1"];
    let found = channel.run(&line, b"");
    assert_eq!(found.out, "record\t{\"name\":\"a\\u009b2J\\u007f\"}\n");
    // --json gives the exact data.
    let found = channel.run(&[&line[..], &["--json"]].concat(), b"");
    assert!(found.out.contains(data), "{}", found.out);

    let chat = r#"{"choices":[{"message":{"content":"Hi\u001b[2J\nthere"}}]}"#;
    let channel = fixed(200, chat);
    let found = channel.run(&["model", "ask", "x", "--model", "openai/m"], b"");
    assert_eq!(found.out, "Hi\\u{1b}[2J\nthere\n");

    let channel = fixed(200, "no JSON \u{1b}[2J");
    let found = channel.run(&["self", "get"], b"");
    assert_eq!(found.out, "no JSON \\u{1b}[2J\n");
    let channel = fixed(400, r#"{"error":{"code":"a\u001b[2J","message":"b"}}"#);
    let found = channel.run(&["self", "get"], b"");
    assert_eq!(found.err.lines().next(), Some("error: a\\u{1b}[2J: b"));

    // A list or an object in a cell is JSON.
    let states = "[{\"entity_id\":\"a.b\",\"state\":\"on\",\"attributes\":\
                  {\"friendly_name\":[\"x\u{9b}2J\u{7f}\"]}}]";
    let channel = fixed(200, states);
    let found = channel.run(&["ha", "list-states"], b"");
    assert!(
        found.out.contains(r#"["x\u009b2J\u007f"]"#),
        "{:?}",
        found.out
    );
    let found = channel.run(&["ha", "list-states", "--json"], b"");
    assert!(found.out.contains("x\u{9b}2J\u{7f}"), "{:?}", found.out);

    let channel = fixed(200, "bytes \u{1b}");
    let path = channel.folder.join("a\u{1b}[2J");
    let line = [
        "file",
        "get",
        "file-0123456789abcdef0123456789abcdef",
        "--output",
        path.to_str().unwrap(),
    ];
    let found = channel.run(&line, b"");
    assert!(found.out.starts_with("7 bytes in "), "{:?}", found.out);
    assert!(found.out.ends_with("a\\u{1b}[2J\n"), "{:?}", found.out);
    assert_eq!(fs::read(&path).unwrap(), b"bytes \x1b");
    fs::remove_file(path).unwrap();
}

/// The one JSON object on stderr.
fn error_of(found: &Done) -> Value {
    assert_eq!(found.err.lines().count(), 1, "{}", found.err);
    serde_json::from_str(&found.err).unwrap()
}

#[test]
fn an_error_with_json_is_one_object() {
    // Two codes with the same exit status, and the seconds of the body.
    for (status, code, seconds, exit) in [
        (409, "inbox_full", Value::Null, 9),
        (409, "conflict", Value::Null, 9),
        (429, "rate_limited", json!(60), 8),
        (429, "rate_limited", json!(1.5), 8),
    ] {
        let body =
            json!({"error": {"code": code, "message": "a\u{9b}\nb", "retry_after": seconds}});
        let channel = fixed(status, &body.to_string());
        let found = channel.run(&["inbox", "add", "x", "--json"], b"");
        assert_eq!((found.code, found.out.as_str()), (exit, ""));
        let error = error_of(&found);
        assert_eq!(error["code"], code);
        assert_eq!(error["message"], "a\u{9b}\nb");
        assert_eq!(error["retry_after"], seconds);
        assert!(error["next"].is_string(), "{error}");
        assert!(!found.err.contains('\u{9b}'), "{:?}", found.err);
        // The text stays without the flag.
        let found = channel.run(&["inbox", "add", "x"], b"");
        assert!(found.err.starts_with("error: "), "{}", found.err);
    }
    // The seconds of the header. A date there is no number of seconds.
    for (value, seconds) in [("7", json!(7)), ("Wed, 30 Dec 2026", Value::Null)] {
        let answer =
            format!("HTTP/1.1 429 X\r\nRetry-After: {value}\r\nContent-Length: 2\r\n\r\n{{}}");
        let channel = fake(move |_, _, mut s| s.write_all(answer.as_bytes()).unwrap());
        let found = channel.run(&["self", "get", "--json"], b"");
        assert_eq!(error_of(&found)["retry_after"], seconds, "{value}");
    }
}

#[test]
fn each_refusal_keeps_the_seconds_to_wait() {
    let limited = r#"{"message":"rate_limited: x","code":"rate_limited"}"#;
    let ping = r#"{"type":"ping"}"#;
    let call = ["agent", "call", "b4d5e6", "data", "GET", "/rooms", "--json"];
    for (args, head, code, exit) in [
        // The handshake of the WebSocket.
        (
            &["ha", "send-commands", ping, "--json"][..],
            "",
            "rate_limited",
            8,
        ),
        // The answer of the other agent.
        (&call, "Hagent-Peer: b4d5e6\r\n", "peer_error", 11),
    ] {
        let answer = format!(
            "HTTP/1.1 429 X\r\n{head}Retry-After: 12\r\nContent-Length: {}\r\n\r\n{limited}",
            limited.len()
        );
        let channel = fake(move |_, _, mut s| s.write_all(answer.as_bytes()).unwrap());
        let found = channel.run(args, b"");
        let error = error_of(&found);
        assert_eq!((found.code, &error["code"]), (exit, &json!(code)));
        assert_eq!(error["retry_after"], 12, "{error}");
        assert!(error["next"].as_str().unwrap().starts_with("wait 12 s; "));
        assert_eq!(
            found.out.trim_end(),
            if head.is_empty() { "" } else { limited }
        );
    }
}

#[test]
fn a_fault_of_the_program_with_json_is_one_object() {
    let channel = fixed(200, "{}");
    for (args, code) in [
        (&["message", "pots", "--json"][..], "usage"),
        (&["--json", "message"], "usage"),
        (&["message", "post", "--json"], "usage"),
        (&["message", "get", "--json", "x", "--nothing"], "usage"),
        // A switch takes no value.
        (&["self", "get", "--json=true"], "usage"),
        (&["file", "upload", "/no/such/file", "--json"], "local"),
    ] {
        let found = channel.run(args, b"");
        let error = error_of(&found);
        assert_eq!(error["code"], code, "{args:?}");
        assert_eq!(error["retry_after"], Value::Null);
    }
    // After "--", it is a text.
    let found = channel.run(&["message", "pots", "--", "--json"], b"");
    assert!(found.err.starts_with("error: usage: "), "{}", found.err);
    assert!(channel.is_quiet());
}

const RECORDS: [&str; 4] = ["radio", "stream-records", "--reconnect", "--json"];

fn last_id(seen: &Seen) -> Option<&str> {
    let mut lines = seen.head.lines();
    lines.find_map(|l| l.strip_prefix("Last-Event-ID: "))
}

fn record(id: u32) -> String {
    format!("id: {id}\nevent: record\ndata: {{\"seq\":{id}}}\n\n")
}

#[test]
fn a_stream_connects_again_after_the_last_event() {
    let refusal = r#"{"error":{"code":"radio_unavailable","message":"not open"}}"#;
    let channel = fake(move |count, _, mut stream| {
        let text = match count {
            // The cut comes inside the next event.
            0 => format!("{STREAM}{}id: 5\nevent: record\nda", record(4)),
            1 => reply(503, "application/json", refusal),
            2 => format!("{STREAM}{}event: error\ndata: {refusal}\n\n", record(5)),
            _ => format!("{STREAM}event: live\ndata: {{\"seq\":9}}\n\n{}", record(10)),
        };
        stream.write_all(text.as_bytes()).unwrap();
    });
    let start = Instant::now();
    let line = [&RECORDS[..], &["--after", "3", "--limit", "3"]].concat();
    let found = channel.run(&line, b"");
    assert_eq!((found.code, found.err.as_str()), (0, ""));
    let ids: Vec<Value> = found
        .out
        .lines()
        .map(|l| serde_json::from_str::<Value>(l).unwrap()["data"]["seq"].clone())
        .collect();
    assert_eq!(ids, [4, 5, 9, 10]);
    let seen: Vec<Seen> = (0..4).map(|_| channel.next()).collect();
    assert_eq!(
        seen.iter().map(last_id).collect::<Vec<_>>(),
        [None, Some("4"), Some("4"), Some("5")]
    );
    assert!(seen.iter().all(|s| s.line == "GET /radio/stream?after=3"));
    // The pauses grow: 1, 2 and 4 seconds. A slow machine only adds time.
    let took = start.elapsed();
    assert!(took >= Duration::from_secs(7), "{took:?}");
}

/// The start of a live stream: the app names the seq before its first record.
const LIVE: &str = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\
                    Hagent-Radio-Seq: 7\r\n\r\n";

#[test]
fn a_stream_with_no_event_yet_goes_on_from_its_place() {
    let caught_up = "event: live\ndata: {\"seq\":9}\n\n";
    let printed_live = "{\"event\":\"live\",\"id\":null,\"data\":{\"seq\":9}}\n";
    for (more, first, place, printed) in [
        // The seq of the app, and no event of the new connection itself.
        (&[][..], format!("{LIVE}: ping\n\n"), Some("7"), ""),
        // The query already has the place, and "live" comes one time.
        (&["--after", "3"], STREAM.to_owned(), None, printed_live),
        // The app read all up to this seq, and no record passed the filter.
        (
            &["--after", "3"],
            format!("{STREAM}{caught_up}"),
            Some("9"),
            printed_live,
        ),
    ] {
        let channel = fake(move |count, _, mut stream| {
            let text = if count == 0 {
                first.clone()
            } else {
                format!("{STREAM}{caught_up}{}", record(10))
            };
            stream.write_all(text.as_bytes()).unwrap();
        });
        let line = [&RECORDS[..], more, &["--limit", "1"]].concat();
        let found = channel.run(&line, b"");
        assert_eq!(found.code, 0, "{}", found.err);
        let last = "{\"event\":\"record\",\"id\":\"10\",\"data\":{\"seq\":10}}\n";
        assert_eq!(found.out, format!("{printed}{last}"), "{more:?}");
        let (one, two) = (channel.next(), channel.next());
        assert_eq!(one.line, two.line);
        assert_eq!((last_id(&one), last_id(&two)), (None, place), "{more:?}");
    }
    // An app that names no place: a new connection could lose records.
    let channel = fake(|_, _, mut s| s.write_all(STREAM.as_bytes()).unwrap());
    let found = channel.run(&RECORDS, b"");
    assert_eq!(
        (found.code, &error_of(&found)["code"]),
        (3, &json!("no_answer"))
    );
}

#[test]
fn the_minimum_interval_goes_on_after_a_cut() {
    let row = |id: u32, scanner: &str, time: f64| {
        format!(
            "id: {id}\nevent: record\ndata: {{\"seq\":{id},\"scanner\":\"{scanner}\",\
             \"address\":\"AA\",\"time\":{time:.1}}}\n\n"
        )
    };
    let channel = fake(move |count, _, mut stream| {
        let rows = match count {
            0 => row(1, "a", 0.0),
            1 => row(2, "a", 1.0),
            _ => row(3, "b", 1.0) + &row(4, "a", 59.9) + &row(5, "a", 60.0) + &row(6, "a", 61.0),
        };
        stream
            .write_all(format!("{STREAM}{rows}").as_bytes())
            .unwrap();
    });
    let line = [
        &RECORDS[..],
        &["--address", "AA", "--min-interval", "60", "--limit", "3"],
    ];
    let found = channel.run(&line.concat(), b"");
    assert_eq!(found.code, 0, "{}", found.err);
    let ids: Vec<Value> = found
        .out
        .lines()
        .map(|l| serde_json::from_str::<Value>(l).unwrap()["id"].clone())
        .collect();
    assert_eq!(ids, ["1", "3", "5"]);
    // The app cannot know the records of an earlier connection.
    let seen = [channel.next(), channel.next(), channel.next()];
    assert_eq!(seen[0].line, "GET /radio/stream?address=AA&min_interval=60");
    assert_eq!(seen[1].line, "GET /radio/stream?address=AA");
    assert_eq!(seen[2].line, "GET /radio/stream?address=AA");
    // A record that did not pass also moves the place.
    assert_eq!(seen.each_ref().map(last_id), [None, Some("1"), Some("2")]);
}

#[test]
fn a_stream_connects_again_only_when_it_can_help() {
    // A refusal that cannot pass is final, before the stream and in it.
    for (status, code, exit) in [
        (403, "scope_denied", 6),
        (403, "agent_off", 10),
        (503, "maintenance", 10),
        (404, "not_found", 5),
    ] {
        for inside in [false, true] {
            let body = json!({"error": {"code": code, "message": "off"}}).to_string();
            let channel = fake(move |count, _, mut stream| {
                let text = match (count, inside) {
                    (0, _) => format!("{STREAM}{}", record(4)),
                    (_, false) => reply(status, "application/json", &body),
                    (_, true) => format!("{STREAM}event: error\ndata: {body}\n\n"),
                };
                stream.write_all(text.as_bytes()).unwrap();
            });
            let found = channel.run(&[&RECORDS[..], &["--for", "20"]].concat(), b"");
            assert_eq!(
                (found.code, &error_of(&found)["code"]),
                (exit, &json!(code))
            );
            channel.next();
            assert_eq!(last_id(&channel.next()), Some("4"));
            assert!(channel.is_quiet());
        }
    }

    // So is a fault of the first connection.
    let channel = fixed(
        503,
        r#"{"error":{"code":"radio_unavailable","message":"x"}}"#,
    );
    let found = channel.run(&RECORDS, b"");
    assert_eq!(found.code, 10);
    channel.next();
    assert!(channel.is_quiet());

    // A message must not go out two times.
    let found = channel.run(&["agent", "stream", "b4", "x", "--reconnect"], b"");
    assert_eq!(found.code, 2);
}

#[test]
fn the_pause_of_a_stream_ends_with_its_time_or_a_signal() {
    let slow = r#"{"error":{"code":"rate_limited","message":"x","retry_after":3600}}"#;
    let channel = fake(move |count, _, mut stream| {
        let text = if count % 2 == 0 {
            format!("{STREAM}event: present\ndata: {{}}\n\n")
        } else {
            reply(429, "application/json", slow)
        };
        stream.write_all(text.as_bytes()).unwrap();
    });
    let line = ["radio", "stream-events", "--reconnect"];
    let start = Instant::now();
    // Without the hour of the app, the next connection would come after 3 s.
    let found = channel.run(&[&line[..], &["--for", "8"]].concat(), b"");
    assert_eq!((found.code, found.out.as_str()), (0, "present\t{}\n"));
    // Without --json, a note tells about each cut.
    let notes: Vec<&str> = found.err.lines().collect();
    assert_eq!(notes.len(), 2, "{notes:?}");
    assert!(notes[0].starts_with("note: ") && notes[0].ends_with(" in 1 s"));
    assert!(notes[1].starts_with("note: ") && notes[1].ends_with(" in 3600 s"));
    // The end does not come before the time of --for.
    assert!(start.elapsed() >= Duration::from_secs(8));
    for _ in 0..2 {
        let seen = channel.next();
        assert_eq!(
            (seen.line.as_str(), last_id(&seen)),
            ("GET /radio/events", None)
        );
    }
    assert!(channel.is_quiet());

    let child = channel.start(&line);
    channel.next();
    channel.next();
    thread::sleep(Duration::from_millis(300));
    signal(&child, "-TERM");
    assert_eq!(done(child).code, 0);
}

#[test]
fn a_decision_sends_the_native_body() {
    let channel = fixed(
        200,
        r#"{"answers":[{"type":"predicate","name":"q","probability":0.90}]}"#,
    );
    let question = r#"{"type":"predicate","name":"q","instructions":"Warm?"}"#;
    let line = [
        "model",
        "decide",
        "-",
        "--model",
        "openai/m",
        "--question",
        question,
        "--question",
        question,
    ];
    let found = channel.run(&line, br#"{"degrees": 30}"#);
    assert_eq!(found.code, 0, "{}", found.err);
    assert!(found.out.contains("probability: 0.90"), "{}", found.out);
    let seen = channel.next();
    assert_eq!(seen.line, "POST /llm/openai/v1/decisions");
    let body = seen.json();
    assert_eq!(body["model"], "openai/m");
    // The input stays a text.
    assert_eq!(body["input"], r#"{"degrees": 30}"#);
    assert_eq!(body["questions"].as_array().unwrap().len(), 2);
    assert_eq!(body["questions"][0]["name"], "q");
    let whole = r#"{"model":"openai/m","input":[{"role":"user"}],"questions":[]}"#;
    let found = channel.run(&["model", "decide", "--body", whole], b"");
    assert_eq!(found.code, 0, "{}", found.err);
    assert_eq!(channel.next().json()["input"][0]["role"], "user");

    let png = channel.folder.join("photo");
    let gif = channel.folder.join("plot.jpg");
    fs::write(&png, b"\x89PNG\r\n\x1a\n").unwrap();
    fs::write(&gif, b"GIF89a").unwrap();
    let png_path = png.to_str().unwrap();
    let gif_path = gif.to_str().unwrap();
    let images = ["--image", png_path, "--image", gif_path];
    let base = r#"{"model":"openai/m","questions":[]}"#;
    let expected = [
        json!({"type":"input_image","image_url":"data:image/png;base64,iVBORw0KGgo="}),
        json!({"type":"input_image","image_url":"data:image/gif;base64,R0lGODlh"}),
    ];
    for text in [None, Some("Compare the two")] {
        let mut line = vec!["model", "decide", "--body", base];
        line.extend(text);
        line.extend(images);
        let found = channel.run(&line, b"");
        assert_eq!(found.code, 0, "{}", found.err);
        let body = channel.next().json();
        let content = body["input"][0]["content"].as_array().unwrap();
        assert_eq!(body["input"][0]["role"], "user");
        if let Some(text) = text {
            assert_eq!(content[0], json!({"type":"input_text","text":text}));
        }
        assert_eq!(&content[usize::from(text.is_some())..], expected);
    }

    for option in [&["text"][..], &["--image", "missing"][..]] {
        let mut line = vec!["model", "decide", "--body", whole];
        line.extend_from_slice(option);
        let found = channel.run(&line, b"");
        assert!(found.err.contains("--body contains input"), "{}", found.err);
        assert_eq!(found.out, "");
    }

    for (bytes, len, error) in [
        (&b"plain text"[..], 10, "is not a PNG"),
        (&b"\x89PNG\r\n\x1a\n"[..], 24 * 1024 * 1024 + 1, "too large"),
    ] {
        let mut file = fs::File::create(&png).unwrap();
        file.write_all(bytes).unwrap();
        file.set_len(len).unwrap();
        let found = channel.run(
            &["model", "decide", "--body", base, "--image", png_path],
            b"",
        );
        assert!(found.err.contains(error), "{}", found.err);
        assert_eq!(found.out, "");
    }
    fs::remove_file(&png).unwrap();
    fs::remove_file(&gif).unwrap();
}

#[test]
fn an_automation_from_stdin_keeps_the_order_of_its_keys() {
    let channel = fixed(201, "{}");
    let config = r#"{"variables":{"z":2,"a":"{{ z + 1 }}"},"alias":"A"}"#;
    let line = [
        "automation",
        "update",
        "automation.a",
        "--base",
        "12",
        "--reason",
        "r",
        "--config",
        "-",
    ];
    let found = channel.run(&line, config.as_bytes());
    assert_eq!(found.code, 0);
    let sent = String::from_utf8(channel.next().body).unwrap();
    assert!(sent.contains(config), "{sent}");
}

/// The program reads a config file into a local file, and sends the local files
/// of a change with their digests, byte for byte.
#[test]
fn config_files_go_through_local_files() {
    let content = "a: 1\r\n# é = x\n";
    let answer = json!({"path": "packages/a.yaml", "digest": "12", "content": content});
    let answer: &'static str = Box::leak(answer.to_string().into_boxed_str());
    let channel = fixed(200, answer);
    let local = channel.folder.join("b=c.yaml");
    let name = local.to_str().unwrap();
    let line = ["config-file", "get", "packages/a.yaml", "--output", name];
    let found = channel.run(&line, b"");
    assert_eq!(found.code, 0, "{}", found.err);
    assert!(found.out.contains("12") && !found.out.contains("a: 1"));
    assert_eq!(channel.next().line, "GET /config-files/packages%2Fa.yaml");
    assert_eq!(fs::read(&local).unwrap(), content.as_bytes());
    let file = format!("packages/a.yaml={name}");
    let new = format!("n.yaml={name}");
    let line = ["config-file", "propose", "--reason", "r", "--file", &file];
    let more = ["--file", &new, "--base", "packages/a.yaml=12"];
    let last = ["--delete", "o.yaml", "--base", "o.yaml=34"];
    let found = channel.run(&[&line[..], &more, &last].concat(), b"");
    assert_eq!(found.code, 0, "{}", found.err);
    assert_eq!(
        channel.next().json(),
        json!({"reason": "r", "files": [
            {"path": "packages/a.yaml", "base": "12", "content": content},
            {"path": "n.yaml", "base": null, "content": content},
            {"path": "o.yaml", "base": "34", "content": null},
        ]})
    );
    // A forgotten digest or a wrong path never becomes another change.
    for wrong in [
        &["--delete", "o.yaml"][..],
        &["--file", "o.yaml"],
        &["--file", &new, "--base", "x.yaml=12"],
        &[],
    ] {
        let line = ["config-file", "propose", "--reason", "r"];
        let found = channel.run(&[&line[..], wrong].concat(), b"");
        assert_eq!(found.code, 2, "{}", found.err);
    }
    fs::remove_file(&local).unwrap();
}

#[test]
fn api_sends_the_bytes_of_the_user() {
    let channel = fixed(200, "[1, 2]");
    let line = [
        "api",
        "post",
        "/x?a=%20b",
        "--body",
        "-",
        "--header",
        "Content-Type: text/x",
    ];
    let found = channel.run(&line, b"{ not json");
    assert_eq!((found.code, found.out.as_str()), (0, "[1, 2]\n"));
    let seen = channel.next();
    assert_eq!(
        (seen.line.as_str(), &seen.body[..]),
        ("POST /x?a=%20b", &b"{ not json"[..])
    );
    assert!(seen.head.contains("Content-Type: text/x\r\n"));
    assert!(!seen.head.contains("application/json"));
}

#[test]
fn a_call_of_a_peer() {
    let channel = fake(|_, seen, mut stream| {
        let peer = "Hagent-Peer: b4\r\n";
        let (status, header, body) = match seen.line.as_str() {
            l if l.contains("/missing") => (404, peer, r#"{"error":{"code":"peer_off"}}"#),
            l if l.contains("/moved") => (302, "Hagent-Peer: b4\r\nLocation: /apis/x\r\n", ""),
            // A refusal of the channel has no Hagent-Peer.
            l if l.contains("/shut") => (
                403,
                "",
                r#"{"error":{"code":"port_closed","message":"no"}}"#,
            ),
            _ => (200, peer, "raw"),
        };
        let text = format!(
            "HTTP/1.1 {status} X\r\n{header}Content-Length: {}\r\n\r\n{body}",
            body.len()
        );
        stream.write_all(text.as_bytes()).unwrap();
    });
    let path = channel.folder.join("out");
    let target = path.to_str().unwrap();
    fs::write(&path, b"\xFF\x00").unwrap();
    let call = ["agent", "call", "b4", "da/ta", "post"];
    let line = [
        &call[..],
        &["/v1/x?a=1", "--body-file", target, "--header", "X-A: b"],
    ]
    .concat();
    let found = channel.run(&line, b"");
    assert_eq!(
        (found.code, found.out.as_str()),
        (0, "raw\n"),
        "{}",
        found.err
    );
    let seen = channel.next();
    assert_eq!(seen.line, "POST /apis/b4/da%2Fta/v1/x?a=1");
    assert_eq!(seen.body, b"\xFF\x00");
    assert!(seen.head.contains("X-A: b\r\n"));

    let line = [&call[..], &["/missing", "--body", "-", "--output", target]].concat();
    let found = channel.run(&line, b"{}");
    assert_eq!(found.code, 11);
    assert_eq!(found.out, "{\"error\":{\"code\":\"peer_off\"}}\n");
    assert!(found.err.starts_with("error: peer_error: HTTP 404\n"));
    assert_eq!(fs::read(&path).unwrap(), b"\xFF\x00");
    assert_eq!(channel.next().body, b"{}");

    let found = channel.run(&[&call[..], &["/shut"]].concat(), b"");
    assert_eq!((found.code, found.out.as_str()), (6, ""));
    assert!(found.err.starts_with("error: port_closed: no\n"));

    let found = channel.run(&[&call[..], &["/moved"]].concat(), b"");
    assert_eq!((found.code, found.out.as_str()), (0, ""));
    assert_eq!(found.err, "note: HTTP 302: /apis/x\n");

    let found = channel.run(&[&call[..], &["/x", "--output", target]].concat(), b"");
    assert_eq!(found.code, 0, "{}", found.err);
    assert_eq!(fs::read(&path).unwrap(), b"raw");
    let both = ["/x", "--body", "a", "--body-file", target];
    assert_eq!(channel.run(&[&call[..], &both].concat(), b"").code, 2);
    fs::remove_file(&path).unwrap();
}

#[test]
fn a_closed_pipe_is_no_error() {
    let body = format!(r#"[{}"x"]"#, "\"long text\",".repeat(50_000));
    let channel = fixed(200, &body);
    let mut child = channel.start(&["api", "GET", "/x"]);
    drop(child.stdout.take());
    let mut code = None;
    wait_for(|| {
        code = child.try_wait().unwrap();
        code.is_some()
    });
    assert_eq!(done(child).err, "");
    assert_eq!(code.unwrap().code(), Some(0));
}
