//! The help and the reference `docs/hagent-cli.md`, both from the table.

use std::fmt::Write as _;

use crate::args::unknown;
use crate::error::{Failure, Result};
use crate::table::{self, Arg, CODES, COMMANDS, Command, EXITS, NOUNS, Run, Ty};

const WIDTH: usize = 78;

pub fn help(names: &[String], all: bool) -> Result<String> {
    let names: Vec<&str> = names.iter().map(String::as_str).collect();
    if all {
        return Ok(each());
    }
    match names[..] {
        [] => Ok(screen()),
        ["exit-codes"] => Ok(codes()),
        [noun, ..] if table::find(noun, "").is_some() => {
            Ok(command(table::find(noun, "").expect("it is there")))
        }
        [noun] if NOUNS.iter().any(|(n, _)| *n == noun) => Ok(group(noun)),
        [noun] => Err(unknown(noun, "")),
        [noun, verb] => table::find(noun, verb)
            .map(command)
            .ok_or_else(|| unknown(noun, verb)),
        _ => Err(Failure::usage("help takes a noun and a verb").next("hagent-cli help")),
    }
}

/// The first screen.
fn screen() -> String {
    let mut out = String::from(
        "hagent-cli: everything that this machine can do through hagent.\n\n\
         hagent-cli NOUN VERB [ARGUMENTS] [--json]\n\n",
    );
    for (noun, _) in NOUNS {
        let verbs: Vec<&str> = verbs(noun).map(|c| c.verb).collect();
        let text = if verbs == [""] {
            "METHOD PATH [--body JSON]: any route of the channel".to_owned()
        } else {
            verbs.join(" ")
        };
        out.push_str(&wrap(&format!("  {noun:<12}"), &text, 14));
    }
    out.push_str(
        "\nhagent-cli help NOUN VERB     the arguments, the route, the errors, an example\n\
         hagent-cli help NOUN          the commands of one noun\n\
         hagent-cli help --all         one line for each command\n\
         hagent-cli help exit-codes    each exit status and error code\n\n\
         A dash (-) as a text or as JSON reads stdin. --json prints the exact answer.\n\
         An error goes to stderr: error: CODE: REASON, then next: WHAT TO DO.\n\
         With --json, it is one JSON object: code, message, retry_after and next.\n\
         Exit: 0 done, 2 usage, 3 no answer, 4 bad request, 5 not found, 6 not allowed,\n\
         7 budget spent, 8 too many calls, 9 wrong state, 10 failed behind hagent.\n",
    );
    out
}

pub fn verbs(noun: &str) -> impl Iterator<Item = &'static Command> {
    COMMANDS.iter().filter(move |c| c.noun == noun)
}

fn each() -> String {
    let width = COMMANDS.iter().map(|c| c.name().len()).max().unwrap_or(0);
    let mut out = String::new();
    for cmd in COMMANDS {
        let _ = writeln!(out, "{:<width$}  {}", cmd.name(), cmd.about);
    }
    out
}

fn group(noun: &str) -> String {
    let about = NOUNS.iter().find(|(n, _)| *n == noun).map_or("", |n| n.1);
    let width = verbs(noun).map(|c| c.verb.len()).max().unwrap_or(0);
    let mut out = format!("{noun}: {about}\n\n");
    for cmd in verbs(noun) {
        let _ = writeln!(out, "  {:<width$}  {}", cmd.verb, cmd.about);
    }
    let _ = write!(
        out,
        "\nhagent-cli help {noun} VERB shows the arguments and an example.\n"
    );
    out
}

fn usage(cmd: &Command) -> String {
    let mut out = format!("hagent-cli {}", cmd.name());
    for arg in cmd.args.iter().filter(|a| a.positional) {
        let dots = if arg.multi { "..." } else { "" };
        let _ = if arg.required {
            write!(out, " {}{dots}", arg.value)
        } else {
            write!(out, " [{}{dots}]", arg.value)
        };
    }
    for arg in cmd.args.iter().filter(|a| !a.positional && a.required) {
        let _ = write!(out, " --{} {}", arg.name, arg.value);
    }
    if cmd.args.iter().any(|a| !a.positional && !a.required) {
        out.push_str(" [flags]");
    }
    out
}

/// The left side of an argument in the help.
fn left(arg: &Arg) -> String {
    if arg.positional {
        arg.value.to_owned()
    } else {
        format!("--{} {}", arg.name, arg.value)
            .trim_end()
            .to_owned()
    }
}

/// The help of an argument, with what its form adds.
fn right(arg: &Arg) -> String {
    let form = match arg.ty {
        Ty::Text | Ty::Raw | Ty::Value => " - reads stdin.",
        Ty::Past => " ISO 8601, or an age: 90s, 30m, 2h, 7d.",
        Ty::Future => " ISO 8601, or a delay: 30m, 2h, 7d.",
        _ => "",
    };
    let need = if arg.required && !arg.positional {
        " Required."
    } else {
        ""
    };
    format!("{}{form}{need}", arg.help)
}

/// The arguments of a command and the flags of each command.
pub fn arguments(cmd: &Command) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = cmd.args.iter().map(|a| (left(a), right(a))).collect();
    if cmd.raw_body() {
        out.push(("--body BODY".into(), "The body. - reads stdin.".into()));
    } else if cmd.takes_body() {
        let text = "The body of the route as a JSON object. The other arguments replace its \
                    fields. - reads stdin.";
        out.push(("--body JSON".into(), text.into()));
    }
    out.push((
        "--json".into(),
        "Print the exact answer of the channel.".into(),
    ));
    let wait = if cmd.run == Run::Inbox {
        "--wait and 30 s more".to_owned()
    } else {
        cmd.wait.to_string()
    };
    out.push((
        "--timeout SECONDS".into(),
        format!("The longest wait for the next bytes. The default is {wait}."),
    ));
    out
}

fn command(cmd: &Command) -> String {
    let mut out = format!("{}\n\nUsage: {}\n\n", cmd.about, usage(cmd));
    let rows = arguments(cmd);
    let width = rows.iter().map(|r| r.0.len()).max().unwrap_or(0).min(24);
    for (name, text) in &rows {
        if name.len() > width {
            let _ = writeln!(out, "  {name}");
            out.push_str(&wrap(&" ".repeat(width + 4), text, width + 4));
        } else {
            out.push_str(&wrap(&format!("  {name:<width$}  "), text, width + 4));
        }
    }
    let _ = write!(out, "\nRoute: {}\n", cmd.routes.join("\n       "));
    out.push_str("Errors:\n");
    let width = cmd.errors.iter().map(|e| e.len()).max().unwrap_or(0);
    for name in cmd.errors {
        if let Some(code) = table::find_code(name) {
            let _ = writeln!(
                out,
                "  {name:<width$}  exit {:<2}  {}",
                code.exit, code.meaning
            );
        }
    }
    out.push_str("  Each command: hagent-cli help exit-codes\n");
    if !cmd.notes.is_empty() {
        out.push('\n');
        out.push_str(&wrap("", cmd.notes, 0));
    }
    let _ = write!(out, "\nExample:\n  {}\n", cmd.example);
    out
}

fn codes() -> String {
    let mut out = String::from("Exit status and the error codes that give it:\n\n");
    for (exit, meaning) in EXITS {
        let _ = writeln!(out, "{exit:>3}  {meaning}");
        for code in CODES.iter().filter(|c| c.exit == *exit) {
            let _ = writeln!(out, "       {:<20}  {}", code.name, code.meaning);
        }
    }
    out.push_str(
        "130  SIGINT before an answer. 143: SIGTERM before an answer.\n     A stream that a \
         signal ends gives 0.\n\nAn error of a provider keeps its own code. Its HTTP status gives \
         the exit status.\n",
    );
    out
}

/// `text` in lines of `WIDTH`, after `first`, each later line with `indent`.
fn wrap(first: &str, text: &str, indent: usize) -> String {
    let mut out = String::new();
    let mut line = first.to_owned();
    let mut empty = true;
    for word in text.split(' ') {
        if !empty && line.chars().count() + 1 + word.chars().count() > WIDTH {
            out.push_str(line.trim_end());
            out.push('\n');
            line = " ".repeat(indent);
            empty = true;
        }
        if !empty {
            line.push(' ');
        }
        line.push_str(word);
        empty = false;
    }
    out.push_str(line.trim_end());
    out.push('\n');
    out
}
