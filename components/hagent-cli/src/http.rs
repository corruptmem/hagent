//! HTTP/1.1 over the channel socket or over TCP: one request on one
//! connection. The program never connects to a proxy, so `HTTP_PROXY` has no
//! effect and each channel call obeys `NO_PROXY`.

use std::env;
use std::fmt::Write as _;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Shutdown, TcpStream, ToSocketAddrs};
use std::os::unix::net::UnixStream;
use std::time::{Duration, Instant};

use crate::error::{Failure, Result};
use crate::signals;

const SOCKET: &str = "/hagent/ipc/hagent.sock";
const URL: &str = "http://127.0.0.1:3180";
const CONNECT: Duration = Duration::from_secs(10);
const MAX_HEAD: usize = 64 * 1024;

/// A connection to the channel.
#[derive(Debug)]
pub struct Conn {
    transport: Transport,
    deadline: Option<(Instant, Duration)>,
}

#[derive(Debug)]
enum Transport {
    Unix(UnixStream),
    Tcp(TcpStream),
}

impl Conn {
    fn new(transport: Transport) -> Self {
        Self {
            transport,
            deadline: None,
        }
    }

    pub fn set_wait(&self, wait: Duration) -> io::Result<()> {
        // A wait of zero means no limit for the system call.
        let wait = Some(wait.max(Duration::from_millis(1)));
        match &self.transport {
            Transport::Unix(s) => s.set_read_timeout(wait),
            Transport::Tcp(s) => s.set_read_timeout(wait),
        }
    }

    /// Wait without a limit.
    pub fn set_no_wait_limit(&self) -> io::Result<()> {
        match &self.transport {
            Transport::Unix(s) => s.set_read_timeout(None),
            Transport::Tcp(s) => s.set_read_timeout(None),
        }
    }

    fn set_write_wait(&self, wait: Duration) -> io::Result<()> {
        match &self.transport {
            Transport::Unix(s) => s.set_write_timeout(Some(wait)),
            Transport::Tcp(s) => s.set_write_timeout(Some(wait)),
        }
    }

    pub fn try_clone(&self) -> io::Result<Self> {
        let transport = match &self.transport {
            Transport::Unix(s) => Transport::Unix(s.try_clone()?),
            Transport::Tcp(s) => Transport::Tcp(s.try_clone()?),
        };
        Ok(Self {
            transport,
            deadline: self.deadline,
        })
    }

    fn read_once(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match &mut self.transport {
            Transport::Unix(s) => s.read(buf),
            Transport::Tcp(s) => s.read(buf),
        }
    }

    pub fn close(&self) {
        let _ = match &self.transport {
            Transport::Unix(s) => s.shutdown(Shutdown::Both),
            Transport::Tcp(s) => s.shutdown(Shutdown::Both),
        };
    }
}

impl Read for Conn {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let Some((end, idle)) = self.deadline else {
            return self.read_once(buf);
        };
        loop {
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(io::ErrorKind::TimedOut.into());
            }
            self.set_wait(left.min(idle))?;
            match self.read_once(buf) {
                // The system can end the wait a little before the deadline.
                Err(err) if left <= idle && is_timeout(&err) => {}
                found => return found,
            }
        }
    }
}

impl Write for Conn {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        match &mut self.transport {
            Transport::Unix(s) => s.write(buf),
            Transport::Tcp(s) => s.write(buf),
        }
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

/// Connect to `HAGENT_SOCKET`, else to `HAGENT_URL`. The second one is only
/// for a failed connect, so no request goes out two times.
pub fn connect() -> Result<Conn> {
    let socket = env::var("HAGENT_SOCKET").unwrap_or_else(|_| SOCKET.to_owned());
    let url = env::var("HAGENT_URL").ok().filter(|u| !u.is_empty());
    let mut faults = Vec::new();
    if !socket.is_empty() {
        match UnixStream::connect(&socket) {
            Ok(stream) => return Ok(Conn::new(Transport::Unix(stream))),
            Err(err) => faults.push(format!("{socket}: {err}")),
        }
    }
    let url = url.unwrap_or_else(|| URL.to_owned());
    match tcp(&url) {
        Ok(stream) => return Ok(Conn::new(Transport::Tcp(stream))),
        Err(err) => faults.push(format!("{url}: {err}")),
    }
    Err(Failure::new("no_channel", faults.join("; ")))
}

fn tcp(url: &str) -> io::Result<TcpStream> {
    let bad = || io::Error::other("HAGENT_URL must be http://HOST:PORT");
    let host = url.strip_prefix("http://").ok_or_else(bad)?;
    let host = host.trim_end_matches('/');
    if host.is_empty() || host.contains(['/', '@', '?']) {
        return Err(bad());
    }
    let port = host.rsplit(':').next().unwrap_or("");
    let address = if port.parse::<u16>().is_ok() && host.contains(':') {
        host.to_owned()
    } else {
        format!("{host}:80")
    };
    let mut last = io::Error::other("the host has no address");
    for found in address.to_socket_addrs()? {
        match TcpStream::connect_timeout(&found, CONNECT) {
            Ok(stream) => return Ok(stream),
            Err(err) => last = err,
        }
    }
    Err(last)
}

/// The `traceparent` of the turn, from the environment (design-machine
/// section 5.11). A value with other characters stays out.
pub fn traceparent() -> Option<String> {
    let value = env::var("TRACEPARENT").ok()?;
    let good = !value.is_empty() && value.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-');
    good.then_some(value)
}

pub struct Request<'a> {
    pub method: &'a str,
    pub target: &'a str,
    pub headers: &'a [(String, String)],
    pub body: Option<&'a [u8]>,
    pub wait: Duration,
    pub watch: Watch,
    /// The time when the program stops to wait for the answer.
    pub end: Option<Instant>,
}

/// What a signal does to a request (`signals`).
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Watch {
    /// Nothing: the default action of the signal ends the program.
    No,
    /// It closes the connection.
    Stream,
    /// It closes the connection until the answer starts to come.
    Answer,
}

pub struct Response {
    pub status: u16,
    headers: Vec<(String, String)>,
    pub body: Body,
}

impl Response {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(n, _)| n.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }

    /// The whole body.
    pub fn read(&mut self) -> Result<Vec<u8>> {
        let mut out = Vec::new();
        self.body.read_to_end(&mut out).map_err(|e| broken(&e))?;
        Ok(out)
    }

    /// The failure of a status of 400 or above.
    pub fn refusal(mut self) -> Failure {
        // The refusal came in time, so the program reads the whole of it.
        self.body.clear_deadline();
        let retry = self.header("retry-after").map(str::to_owned);
        match self.read() {
            Ok(body) => Failure::refusal(self.status, &body, retry.as_deref()),
            Err(err) => err,
        }
    }
}

/// The failure of a read or a write on an open connection.
pub fn broken(err: &io::Error) -> Failure {
    if is_timeout(err) {
        return Failure::new("timeout", "the channel sent nothing in time");
    }
    Failure::new("no_answer", format!("the connection ended early: {err}"))
}

pub fn is_timeout(err: &io::Error) -> bool {
    matches!(
        err.kind(),
        io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
    )
}

pub fn send(conn: Conn, request: &Request) -> Result<Response> {
    let ready = conn
        .set_wait(request.wait)
        .and_then(|()| conn.set_write_wait(request.wait));
    ready.map_err(|e| Failure::local(e.to_string()))?;
    if request.watch != Watch::No {
        signals::watch(&conn).map_err(|e| Failure::local(e.to_string()))?;
    }
    let mut head = format!(
        "{} {} HTTP/1.1\r\nHost: 127.0.0.1:3180\r\nConnection: close\r\nAccept: */*\r\n\
         User-Agent: hagent-cli\r\n",
        request.method, request.target
    );
    let named = |name: &str| {
        request
            .headers
            .iter()
            .any(|(n, _)| n.eq_ignore_ascii_case(name))
    };
    for (name, value) in request.headers {
        let _ = write!(head, "{name}: {value}\r\n");
    }
    if !named("traceparent")
        && let Some(value) = traceparent()
    {
        let _ = write!(head, "traceparent: {value}\r\n");
    }
    if let Some(body) = request.body {
        let _ = write!(head, "Content-Length: {}\r\n", body.len());
    } else if !matches!(request.method, "GET" | "HEAD") {
        head.push_str("Content-Length: 0\r\n");
    }
    head.push_str("\r\n");
    let mut conn = conn;
    conn.deadline = request.end.map(|end| (end, request.wait));
    // The channel can refuse a body before it read the whole of it. So a
    // failed write still reads the answer.
    let wrote = conn
        .write_all(head.as_bytes())
        .and_then(|()| conn.write_all(request.body.unwrap_or_default()));
    let mut reader = BufReader::new(conn);
    if request.watch == Watch::Answer {
        // A signal can end the wait before `signals` knows it. So wait again:
        // `signals` notes the signal and then closes the connection.
        loop {
            match reader.fill_buf() {
                Ok(start) if !start.is_empty() => signals::keep(),
                Ok(_) => {}
                Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
                Err(err) => return Err(broken(&err)),
            }
            break;
        }
    }
    match read_head(&mut reader, request.method) {
        Ok(response) => {
            let _ = wrote;
            Ok(from_head(response, reader))
        }
        Err(err) => Err(broken(&wrote.err().unwrap_or(err))),
    }
}

struct Head {
    status: u16,
    headers: Vec<(String, String)>,
    kind: Kind,
}

fn from_head(head: Head, reader: BufReader<Conn>) -> Response {
    Response {
        status: head.status,
        headers: head.headers,
        body: Body {
            reader,
            kind: head.kind,
        },
    }
}

fn bad(text: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, text)
}

fn read_head(reader: &mut impl BufRead, method: &str) -> io::Result<Head> {
    loop {
        let mut raw = Vec::new();
        while !raw.ends_with(b"\r\n\r\n") {
            let room = MAX_HEAD.saturating_sub(raw.len()) as u64;
            if reader.by_ref().take(room).read_until(b'\n', &mut raw)? == 0 {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "no whole HTTP header",
                ));
            }
        }
        let mut found = [httparse::EMPTY_HEADER; 64];
        let mut parsed = httparse::Response::new(&mut found);
        let done = parsed.parse(&raw).map_err(|e| bad(&e.to_string()))?;
        if done.is_partial() {
            return Err(bad("the HTTP header is not whole"));
        }
        let status = parsed.code.unwrap_or(0);
        if (100..200).contains(&status) && status != 101 {
            continue;
        }
        let headers: Vec<(String, String)> = parsed
            .headers
            .iter()
            .map(|h| {
                (
                    h.name.to_owned(),
                    String::from_utf8_lossy(h.value).into_owned(),
                )
            })
            .collect();
        let get = |name: &str| {
            headers
                .iter()
                .find(|(n, _)| n.eq_ignore_ascii_case(name))
                .map(|(_, v)| v.as_str())
        };
        let chunked =
            get("transfer-encoding").is_some_and(|v| v.to_ascii_lowercase().contains("chunked"));
        let kind = if method == "HEAD" || status == 204 || status == 304 {
            Kind::Length(0)
        } else if chunked {
            Kind::Chunked {
                left: 0,
                first: true,
            }
        } else if let Some(length) = get("content-length") {
            Kind::Length(
                length
                    .trim()
                    .parse()
                    .map_err(|_| bad("bad content-length"))?,
            )
        } else {
            Kind::Close
        };
        return Ok(Head {
            status,
            headers,
            kind,
        });
    }
}

enum Kind {
    Length(u64),
    Chunked {
        left: u64,
        first: bool,
    },
    /// The end of the connection ends the body.
    Close,
    Done,
}

/// The body of an answer. A body that ends too early is an error.
pub struct Body {
    reader: BufReader<Conn>,
    kind: Kind,
}

impl Body {
    /// Apply the deadline to each socket read, including reads inside an event.
    pub fn set_deadline(&mut self, end: Instant, idle: Duration) {
        self.reader.get_mut().deadline = Some((end, idle));
    }

    fn clear_deadline(&mut self) {
        let conn = self.reader.get_mut();
        if let Some((_, idle)) = conn.deadline.take() {
            let _ = conn.set_wait(idle);
        }
    }

    fn line(&mut self) -> io::Result<String> {
        let mut line = Vec::new();
        self.reader
            .by_ref()
            .take(1024)
            .read_until(b'\n', &mut line)?;
        if !line.ends_with(b"\n") {
            return Err(cut());
        }
        Ok(String::from_utf8_lossy(&line).trim().to_owned())
    }
}

fn cut() -> io::Error {
    io::Error::new(io::ErrorKind::UnexpectedEof, "the answer is not whole")
}

impl Read for Body {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        if let Kind::Chunked { left: 0, first } = self.kind {
            if !first {
                self.line()?;
            }
            let line = self.line()?;
            let size = line.split(';').next().unwrap_or("").trim();
            let size = u64::from_str_radix(size, 16).map_err(|_| bad("bad chunk size"))?;
            if size == 0 {
                while !self.line()?.is_empty() {}
                self.kind = Kind::Done;
                return Ok(0);
            }
            self.kind = Kind::Chunked {
                left: size,
                first: false,
            };
        }
        let left = match self.kind {
            Kind::Length(left) | Kind::Chunked { left, .. } => left,
            Kind::Close => u64::MAX,
            Kind::Done => 0,
        };
        if left == 0 {
            return Ok(0);
        }
        let most = usize::try_from(left).unwrap_or(usize::MAX).min(buf.len());
        let read = self.reader.read(&mut buf[..most])?;
        match &mut self.kind {
            Kind::Length(left) | Kind::Chunked { left, .. } => {
                if read == 0 {
                    return Err(cut());
                }
                *left -= read as u64;
            }
            Kind::Close | Kind::Done => {}
        }
        Ok(read)
    }
}

/// `text` as one path segment or one query value.
pub fn quote(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for b in text.bytes() {
        if b.is_ascii_alphanumeric() || b"-._~".contains(&b) {
            out.push(char::from(b));
        } else {
            let _ = write!(out, "%{b:02X}");
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread;

    /// The answer of a server that sends `reply` and closes.
    fn answer(reply: &'static [u8]) -> Result<Response> {
        let (ours, mut theirs) = UnixStream::pair().unwrap();
        let server = thread::spawn(move || {
            let mut buf = [0; 4096];
            let _ = theirs.read(&mut buf);
            theirs.write_all(reply).unwrap();
        });
        let request = Request {
            method: "GET",
            target: "/self",
            headers: &[],
            body: None,
            wait: Duration::from_secs(30),
            watch: Watch::No,
            end: None,
        };
        let found = send(Conn::new(Transport::Unix(ours)), &request);
        server.join().unwrap();
        found
    }

    #[test]
    fn a_body_with_a_length_and_with_chunks() {
        let mut plain = answer(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}").unwrap();
        assert_eq!(plain.read().unwrap(), b"{}");
        let mut chunks = answer(
            b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n\
              3\r\nabc\r\nA;x=y\r\n0123456789\r\n0\r\n\r\n",
        )
        .unwrap();
        assert_eq!(chunks.read().unwrap(), b"abc0123456789");
    }

    #[test]
    fn a_cut_body_is_a_failure() {
        for reply in [
            &b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n{}"[..],
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n9\r\nabc",
        ] {
            let failure = answer(reply).unwrap().read().unwrap_err();
            assert_eq!((failure.code.as_str(), failure.exit), ("no_answer", 3));
        }
        assert_eq!(answer(b"").err().unwrap().exit, 3);
        assert_eq!(answer(b"HTTP/1.1 200 OK\r\nConte").err().unwrap().exit, 3);
    }

    #[test]
    fn quote_keeps_a_value_in_its_place() {
        assert_eq!(
            quote("2026-12-10T10:00:00+00:00"),
            "2026-12-10T10%3A00%3A00%2B00%3A00"
        );
        assert_eq!(quote("a/../b?c#d&é"), "a%2F..%2Fb%3Fc%23d%26%C3%A9");
    }
}
