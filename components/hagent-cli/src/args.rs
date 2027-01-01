//! The command line: from words to a command and its values. It sends
//! nothing.

use std::io::{self, IsTerminal, Read};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value};

use crate::error::{Failure, Result};
use crate::table::{self, Arg, COMMANDS, Command, NOUNS, Run, To, Ty};

pub enum Parsed {
    Help(Vec<String>, bool),
    Command(Box<Args>),
}

pub struct Args {
    pub cmd: &'static Command,
    values: Vec<(&'static str, Value)>,
    pub json: bool,
    pub wait: Option<Duration>,
    /// The words of `--body`, before the JSON check.
    pub body: Option<Vec<u8>>,
}

impl Args {
    /// Each value of an argument.
    pub fn all(&self, name: &str) -> Vec<&Value> {
        debug_assert!(
            self.cmd.args.iter().any(|a| a.name == name),
            "{name} is no argument of {}",
            self.cmd.name()
        );
        self.values
            .iter()
            .filter(|(n, _)| *n == name)
            .map(|(_, v)| v)
            .collect()
    }

    pub fn value(&self, name: &str) -> Option<&Value> {
        self.all(name).first().copied()
    }

    pub fn text(&self, name: &str) -> Option<&str> {
        self.value(name).and_then(Value::as_str)
    }

    pub fn texts(&self, name: &str) -> Vec<&str> {
        self.all(name)
            .into_iter()
            .filter_map(Value::as_str)
            .collect()
    }

    pub fn is_on(&self, name: &str) -> bool {
        self.value(name).is_some()
    }

    pub fn number(&self, name: &str) -> Option<f64> {
        self.value(name).and_then(|v| v.to_string().parse().ok())
    }

    pub fn seconds(&self, name: &str) -> Result<Option<Duration>> {
        self.number(name)
            .map(|n| {
                Duration::try_from_secs_f64(n)
                    .map_err(|_| Failure::usage(format!("--{name} is not a time in seconds")))
            })
            .transpose()
    }

    /// The time when `--for` ends.
    pub fn end(&self) -> Result<Option<Instant>> {
        self.seconds("for")?
            .map(|d| {
                Instant::now()
                    .checked_add(d)
                    .ok_or_else(|| Failure::usage("--for is too long"))
            })
            .transpose()
    }

    /// `--body` as a JSON object, else an empty object.
    pub fn body_object(&self) -> Result<Map<String, Value>> {
        let Some(raw) = &self.body else {
            return Ok(Map::new());
        };
        match serde_json::from_slice(raw) {
            Ok(Value::Object(found)) => Ok(found),
            Ok(_) => Err(Failure::usage("--body is not a JSON object")),
            Err(err) => Err(Failure::usage(format!("--body is not JSON: {err}"))),
        }
    }
}

pub fn parse(words: &[String]) -> Result<Parsed> {
    let mut plain = Vec::new();
    for word in words {
        if word == "--help" || word == "-h" {
            let names = plain.into_iter().take(2).collect();
            return Ok(Parsed::Help(names, false));
        }
        if word == "--" {
            break;
        }
        if !word.starts_with('-') {
            plain.push(word.clone());
        }
    }
    let Some(noun) = words.first() else {
        return Ok(Parsed::Help(Vec::new(), false));
    };
    if noun == "help" {
        let all = words.iter().any(|w| w == "--all");
        let names = words[1..].iter().filter(|w| *w != "--all").cloned();
        return Ok(Parsed::Help(names.collect(), all));
    }
    let (cmd, rest) = command(words)?;
    read(cmd, rest).map(|args| Parsed::Command(Box::new(args)))
}

fn command(words: &[String]) -> Result<(&'static Command, &[String])> {
    let noun = words[0].as_str();
    if let Some(cmd) = table::find(noun, "") {
        return Ok((cmd, &words[1..]));
    }
    let verb = words.get(1).map_or("", String::as_str);
    if let Some(cmd) = table::find(noun, verb) {
        return Ok((cmd, &words[2..]));
    }
    let given = if verb.starts_with('-') { "" } else { verb };
    Err(unknown(noun, given))
}

/// The failure of an unknown command, with the nearest commands.
pub fn unknown(noun: &str, verb: &str) -> Failure {
    let known = NOUNS.iter().any(|(n, _)| *n == noun);
    let reason = if known && verb.is_empty() {
        format!("{noun} needs a verb")
    } else {
        format!("no command {}", format!("{noun} {verb}").trim_end())
    };
    let names: Vec<String> = nearest(noun, verb)
        .iter()
        .map(|c| format!("hagent-cli {}", c.name()))
        .collect();
    let help = if known {
        format!("hagent-cli help {noun}")
    } else {
        "hagent-cli help".to_owned()
    };
    Failure::usage(reason).next(format!(
        "the nearest commands: {}. {help} lists the commands",
        names.join(", ")
    ))
}

/// The three commands that look most like `noun verb`.
pub fn nearest(noun: &str, verb: &str) -> Vec<&'static Command> {
    // `states`, `get_state` and `list-states` have the same stem.
    let stems = |text: &str| -> Vec<String> {
        text.to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| !w.is_empty())
            .map(|w| w.strip_suffix('s').unwrap_or(w).to_owned())
            .collect()
    };
    let given = stems(&format!("{noun} {verb}"));
    let known = NOUNS.iter().any(|(n, _)| *n == noun);
    let mut scored: Vec<(usize, usize, &Command)> = COMMANDS
        .iter()
        .enumerate()
        .map(|(place, cmd)| {
            let have = stems(&cmd.name());
            let far: usize = given
                .iter()
                .map(|g| {
                    let near = have
                        .iter()
                        .map(|h| distance(g, h) * 6 / g.len().max(h.len()));
                    near.min().unwrap_or(6)
                })
                .sum();
            // A right noun is no typing error: `inbox list` is not `input list`.
            let far = far + if known && cmd.noun != noun { 3 } else { 0 };
            // A word of the command that the user did not write counts a little.
            let extra = have.iter().filter(|h| !given.contains(h)).count();
            let other = usize::from(cmd.noun != noun);
            (far * 4 + extra + other, place, cmd)
        })
        .collect();
    scored.sort_by_key(|(score, place, _)| (*score, *place));
    scored.into_iter().take(3).map(|(_, _, cmd)| cmd).collect()
}

/// The edit distance of two words.
fn distance(a: &str, b: &str) -> usize {
    let b: Vec<char> = b.chars().collect();
    let mut row: Vec<usize> = (0..=b.len()).collect();
    for (i, x) in a.chars().enumerate() {
        let mut corner = row[0];
        row[0] = i + 1;
        for (j, y) in b.iter().enumerate() {
            let change = corner + usize::from(x != *y);
            corner = row[j + 1];
            row[j + 1] = change.min(row[j] + 1).min(corner + 1);
        }
    }
    row[b.len()]
}

/// A word that is a value, not a flag: also `-` (stdin), a negative number and
/// a text that starts with a list item.
fn is_value(word: &str) -> bool {
    !word.starts_with('-')
        || word == "-"
        || word[1..].starts_with(|c: char| c.is_ascii_digit() || c == '.' || c.is_whitespace())
        || word.contains('\n')
}

fn read(cmd: &'static Command, words: &[String]) -> Result<Args> {
    read_words(cmd, words).map_err(|e| hint(cmd, e))
}

/// A usage failure with no next step points to the help of its command.
pub fn hint(cmd: &Command, failure: Failure) -> Failure {
    if failure.code != "usage" || !failure.next.is_empty() {
        return failure;
    }
    let next = format!("hagent-cli help {} shows the arguments", cmd.name());
    failure.next(next.replace("  ", " "))
}

fn read_words(cmd: &'static Command, words: &[String]) -> Result<Args> {
    let mut args = Args {
        cmd,
        values: Vec::new(),
        json: false,
        wait: None,
        body: None,
    };
    let mut arguments: Vec<(&Arg, String)> = Vec::new();
    let mut body = None;
    let mut stdin_readers = usize::from(cmd.run == Run::Draft);
    let mut positional: Vec<&String> = Vec::new();
    let mut words = words.iter();
    let mut flags = true;
    while let Some(word) = words.next() {
        if flags && word == "--" {
            flags = false;
            continue;
        }
        if !flags || is_value(word) {
            positional.push(word);
            continue;
        }
        let (name, inline) = match word.split_once('=') {
            Some((name, value)) => (name, Some(value.to_owned())),
            None => (word.as_str(), None),
        };
        let mut value = || -> Result<String> {
            if let Some(value) = &inline {
                return Ok(value.clone());
            }
            match words.next() {
                Some(v) if is_value(v) => Ok(v.clone()),
                _ => Err(Failure::usage(format!("{name} needs a value"))),
            }
        };
        let bare = name.strip_prefix("--").unwrap_or("");
        let own = cmd
            .args
            .iter()
            .find(|a| !a.positional && !bare.is_empty() && a.name == bare);
        if let Some(arg) = own {
            let raw = if arg.ty == Ty::Switch {
                if inline.is_some() {
                    return Err(Failure::usage(format!("{name} takes no value")));
                }
                String::new()
            } else {
                value()?
            };
            if !arg.multi && arguments.iter().any(|(seen, _)| seen.name == arg.name) {
                return Err(Failure::usage(format!("{name} can come once only")));
            }
            arguments.push((arg, raw));
            continue;
        }
        match name {
            "--json" if inline.is_some() => {
                return Err(Failure::usage("--json takes no value"));
            }
            "--json" => args.json = true,
            "--timeout" => {
                let seconds = value()?.parse::<f64>().ok();
                let wait = seconds.and_then(|s| Duration::try_from_secs_f64(s).ok());
                let wait = wait.filter(|w| !w.is_zero());
                args.wait = Some(
                    wait.ok_or_else(|| Failure::usage("--timeout is a time in seconds above 0"))?,
                );
            }
            "--body" if cmd.takes_body() => {
                let raw = value()?;
                stdin_readers += usize::from(raw == "-");
                body = Some(raw);
            }
            _ => return Err(unknown_flag(cmd, name)),
        }
    }
    place(cmd, &positional, &mut arguments)?;
    stdin_readers += arguments
        .iter()
        .filter(|(arg, raw)| {
            raw == "-"
                && (matches!(arg.ty, Ty::Text | Ty::Raw | Ty::Value)
                    || (cmd.run == Run::Upload && arg.name == "path"))
        })
        .count();
    if stdin_readers > 1 {
        return Err(Failure::usage("only one argument can read stdin"));
    }
    args.body = match body {
        Some(raw) if raw == "-" => Some(read_stdin()?),
        Some(raw) => Some(raw.into_bytes()),
        None => None,
    };
    for (arg, raw) in arguments {
        args.values.push((arg.name, convert(arg, &raw)?));
    }
    check(&args)?;
    Ok(args)
}

fn unknown_flag(cmd: &Command, name: &str) -> Failure {
    let mut names: Vec<&str> = cmd
        .args
        .iter()
        .filter(|a| !a.positional)
        .map(|a| a.name)
        .collect();
    names.extend(["json", "timeout"]);
    if cmd.takes_body() {
        names.push("body");
    }
    names.sort_by_key(|n| distance(name.trim_start_matches('-'), n));
    let near: Vec<String> = names.iter().take(3).map(|n| format!("--{n}")).collect();
    Failure::usage(format!("{} has no flag {name}", cmd.name())).next(format!(
        "the nearest flags: {}. hagent-cli help {} shows the arguments",
        near.join(", "),
        cmd.name()
    ))
}

fn place(
    cmd: &'static Command,
    words: &[&String],
    arguments: &mut Vec<(&'static Arg, String)>,
) -> Result<()> {
    let slots: Vec<&'static Arg> = cmd.args.iter().filter(|a| a.positional).collect();
    for (index, word) in words.iter().enumerate() {
        let slot = slots
            .get(index)
            .or_else(|| slots.last().filter(|s| s.multi))
            .copied()
            .ok_or_else(|| {
                Failure::usage(format!(
                    "{word:?} is one argument too many; put a text with spaces in quotes"
                ))
            })?;
        arguments.push((slot, (*word).clone()));
    }
    Ok(())
}

/// Each required argument is there, or `--body` has its field.
fn check(args: &Args) -> Result<()> {
    let body = if args.cmd.raw_body() {
        Map::new()
    } else {
        args.body_object()?
    };
    for arg in args.cmd.args.iter().filter(|a| a.required) {
        let in_body = matches!(arg.to, To::Body(field) if body.contains_key(field));
        if !in_body && !args.is_on(arg.name) {
            let name = if arg.positional {
                arg.value.to_owned()
            } else {
                format!("--{}", arg.name)
            };
            return Err(Failure::usage(format!(
                "{} needs {name}: {}",
                args.cmd.name(),
                arg.help
            )));
        }
    }
    Ok(())
}

fn stdin_text() -> Result<String> {
    String::from_utf8(read_stdin()?).map_err(|_| Failure::usage("stdin is not UTF-8 text"))
}

/// The whole of stdin. A terminal is refused: the program never waits for a
/// person.
pub fn read_stdin() -> Result<Vec<u8>> {
    not_a_terminal()?;
    let mut out = Vec::new();
    io::stdin()
        .lock()
        .read_to_end(&mut out)
        .map_err(|e| Failure::local(format!("stdin: {e}")))?;
    Ok(out)
}

pub fn not_a_terminal() -> Result<()> {
    if io::stdin().is_terminal() {
        return Err(Failure::usage(
            "stdin is a terminal: pipe the input into the program",
        ));
    }
    Ok(())
}

fn convert(arg: &Arg, raw: &str) -> Result<Value> {
    let bad = |what: &str| {
        let name = if arg.positional { arg.value } else { arg.name };
        Failure::usage(format!("{name} is not {what}: {raw:?}"))
    };
    Ok(match arg.ty {
        Ty::Switch => Value::Bool(true),
        Ty::Text | Ty::Raw if raw == "-" => Value::from(stdin_text()?),
        Ty::Word | Ty::Text | Ty::Raw => Value::from(raw),
        Ty::Int => Value::from(raw.parse::<i64>().map_err(|_| bad("a whole number"))?),
        Ty::Num => {
            // A whole number stays whole: the app refuses 40.0 for a count.
            if let Ok(whole) = raw.parse::<i64>() {
                return Ok(Value::from(whole));
            }
            let number = raw.parse::<f64>().ok().filter(|n| n.is_finite());
            Value::from(number.ok_or_else(|| bad("a number"))?)
        }
        Ty::OnOff => match raw {
            "on" => Value::Bool(true),
            "off" => Value::Bool(false),
            _ => return Err(bad("on or off")),
        },
        Ty::Bool => Value::Bool(raw.parse().map_err(|_| bad("true or false"))?),
        Ty::Value => {
            let text = if raw == "-" {
                stdin_text()?
            } else {
                raw.to_owned()
            };
            json_or_text(&text)
        }
        Ty::Past => Value::from(time(raw, false).ok_or_else(|| bad("a time"))?),
        Ty::Future if span(raw).is_some_and(|s| s < MIN_DELAY) => {
            return Err(bad("1 minute or more from now"));
        }
        Ty::Future => Value::from(time(raw, true).ok_or_else(|| bad("a time"))?),
    })
}

/// The JSON value of `text`, else `text` itself.
pub fn json_or_text(text: &str) -> Value {
    serde_json::from_str(text).unwrap_or_else(|_| Value::from(text))
}

/// The shortest delay that the app takes for the end of a question.
const MIN_DELAY: u64 = 60;

/// The seconds of an age or a delay (`90s`, `30m`, `2h`, `7d`).
fn span(text: &str) -> Option<u64> {
    let text = text.trim();
    let unit = match text.chars().last()? {
        's' => 1,
        'm' => 60,
        'h' => 3600,
        'd' => 86400,
        _ => return None,
    };
    text[..text.len() - 1]
        .parse::<u64>()
        .ok()?
        .checked_mul(unit)
}

/// A time for the channel: `text` itself, or the time of an age or a delay
/// (`90s`, `30m`, `2h`, `7d`).
fn time(text: &str, future: bool) -> Option<String> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    if !text.ends_with(['s', 'm', 'h', 'd']) {
        return Some(text.to_owned());
    }
    let delta = span(text)?;
    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
    let at = if future {
        now.checked_add(delta)?
    } else {
        now.checked_sub(delta)?
    };
    Some(iso(at))
}

/// ISO 8601 text in UTC of seconds since the epoch.
fn iso(at: u64) -> String {
    let (days, rest) = (at / 86400, at % 86400);
    // The civil calendar from a day count (Howard Hinnant, days_from_civil).
    let z = days + 719_468;
    let era = z / 146_097;
    let doe = z % 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + u64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}+00:00",
        rest / 3600,
        rest / 60 % 60,
        rest % 60
    )
}

#[cfg(test)]
pub fn parse_line(line: &[&str]) -> Result<Args> {
    let words: Vec<String> = line.iter().map(|w| (*w).to_owned()).collect();
    match parse(&words)? {
        Parsed::Command(args) => Ok(*args),
        Parsed::Help(..) => panic!("help"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn names(noun: &str, verb: &str) -> Vec<String> {
        nearest(noun, verb).iter().map(|c| c.name()).collect()
    }

    #[test]
    fn an_unknown_command_names_the_nearest() {
        assert_eq!(names("message", "pots")[0], "message post");
        assert_eq!(names("states", "list")[0], "ha list-states");
        assert_eq!(names("ha", "states")[0], "ha list-states");
        assert_eq!(names("ha", "call_service")[0], "ha call-service");
        assert_eq!(names("inbox", "list")[0].split(' ').next(), Some("inbox"));
        assert_eq!(names("mesage", "post")[0], "message post");
        assert_eq!(names("inputs", "list")[0], "input list");
        let failure = parse_line(&["message", "pots"]).err().unwrap();
        assert_eq!(failure.exit, 2);
        assert!(failure.next.contains("hagent-cli message post"));
        assert!(
            parse_line(&["message"])
                .err()
                .unwrap()
                .reason
                .contains("needs a verb")
        );
    }

    #[test]
    fn an_unknown_flag_names_the_nearest() {
        let failure = parse_line(&["message", "post", "x", "--titel", "y"])
            .err()
            .unwrap();
        assert!(failure.next.starts_with("the nearest flags: --title"));
    }

    #[test]
    fn values_and_flags() {
        let args = parse_line(&["output", "set-value", "level", "-3.20", "--json"]).unwrap();
        assert_eq!(args.value("value").unwrap().to_string(), "-3.20");
        assert!(args.json);
        let args = parse_line(&["message", "post", "--title=--x", "--", "--text"]).unwrap();
        assert_eq!(args.text("text"), Some("--text"));
        assert_eq!(args.text("title"), Some("--x"));
        for line in [
            &["message", "post"][..],
            &["message", "post", "a", "b"],
            &["message", "post", "a", "--title"],
            &["message", "post", "a", "--title", "--pin"],
            &["message", "post", "a", "--title", "x", "--title", "y"],
            &["message", "post", "a", "--pin=1"],
            &["message", "list", "--limit", "x"],
            &["message", "list", "--timeout", "0"],
            &["message", "list", "--body", "{}"],
            &["message", "post", "a", "--body", "[]"],
        ] {
            assert_eq!(parse_line(line).err().map(|f| f.exit), Some(2), "{line:?}");
        }
    }

    #[test]
    fn a_markdown_list_is_a_text() {
        for text in ["- one", "- one\n- two", "---\ntitle: x"] {
            let args = parse_line(&["message", "post", text]).unwrap();
            assert_eq!(args.text("text"), Some(text));
        }
    }

    #[test]
    fn a_body_can_hold_a_required_field() {
        assert!(parse_line(&["message", "post", "--body", r#"{"text": "x"}"#]).is_ok());
    }

    #[test]
    fn two_stdin_readers_are_refused_before_reading() {
        for line in [
            &["model", "decide", "-", "--question=-"][..],
            &["message", "post", "-", "--body=-"][..],
            &["message", "stream", "--body=-"][..],
        ] {
            let failure = parse_line(line).err().unwrap();
            assert_eq!(failure.reason, "only one argument can read stdin");
        }
    }

    #[test]
    fn times() {
        assert_eq!(iso(0), "1970-01-01T00:00:00+00:00");
        assert_eq!(iso(951_782_400), "2000-02-29T00:00:00+00:00");
        assert_eq!(iso(1_798_761_599), "2026-12-31T23:59:59+00:00");
        assert_eq!(time("2026-12-10", false).unwrap(), "2026-12-10");
        assert!(time("2h", false).unwrap() < time("2h", true).unwrap());
        assert_eq!(time("xh", false), None);
    }
}
