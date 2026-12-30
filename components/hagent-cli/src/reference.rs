//! The reference `docs/hagent-cli.md`. Only the tests make it, so it is not in
//! the program.

use std::fmt::Write as _;

use crate::help::{arguments, verbs};
use crate::table::{CODES, Command, EXITS, NOUNS, Run, To};

/// The text of `docs/hagent-cli.md`.
pub fn reference() -> String {
    let mut out = String::from(
        "# hagent-cli\n\n\
         <!-- Generated from components/hagent-cli/src/table.rs. Do not edit. In\n\
         components/hagent-cli, run: HAGENT_CLI_WRITE_DOCS=1 cargo test reference -->\n\n\
         hagent-cli is a command-line program in each machine. It gives a machine agent\n\
         each function of the channel. The channel is the connection from the machine to\n\
         hagent (`docs/design-machine.md`, sections 3 to 5). The program is at\n\
         `/hagent/bin/hagent-cli`. Start with `hagent-cli help`.\n\n\
         The channel decides what is allowed. The program adds no rule of its own.\n\n\
         ## Exit status\n\n| Exit | Meaning | Error codes |\n|---|---|---|\n",
    );
    for (exit, meaning) in EXITS {
        let names: Vec<String> = CODES
            .iter()
            .filter(|c| c.exit == *exit)
            .map(|c| format!("`{}`", c.name))
            .collect();
        let _ = writeln!(out, "| {exit} | {meaning} | {} |", names.join(", "));
    }
    out.push_str(
        "| 130, 143 | SIGINT, SIGTERM before an answer. A stream that a signal ends gives 0. | |\n\n\
         An error goes to stderr as a text: `error: CODE: REASON`, then `next: WHAT TO DO`. With\n\
         `--json`, it is one JSON object on one line:\n\n\
         ```json\n\
         {\"code\":\"rate_limited\",\"message\":\"...\",\"retry_after\":60,\"next\":\"...\"}\n\
         ```\n\n\
         `retry_after` is the number of seconds to wait, or `null`. Two codes can have the same exit\n\
         status, so a program reads `code`.\n",
    );
    for (noun, about) in NOUNS {
        let _ = write!(out, "\n## {noun}\n\n{about}.\n");
        for cmd in verbs(noun) {
            entry(&mut out, cmd);
        }
    }
    out
}

fn entry(out: &mut String, cmd: &Command) {
    let _ = write!(out, "\n### hagent-cli {}\n\n{}\n\n", cmd.name(), cmd.about);
    let routes: Vec<String> = cmd.routes.iter().map(|r| format!("`{r}`")).collect();
    let lead = if cmd.run == Run::Api {
        "Routes that only this command reaches"
    } else {
        "Route"
    };
    let _ = write!(out, "{lead}: {}\n\n", routes.join(", "));
    out.push_str("| Argument | Meaning |\n|---|---|\n");
    for (name, text) in arguments(cmd) {
        let _ = writeln!(out, "| `{name}` | {} |", text.replace('|', "\\|"));
    }
    let fields = fields(cmd);
    if !fields.is_empty() && cmd.run != Run::Api {
        let _ = write!(out, "\nBody fields with another name: {fields}.\n");
    }
    if !cmd.errors.is_empty() {
        let errors: Vec<String> = cmd.errors.iter().map(|e| format!("`{e}`")).collect();
        let _ = write!(out, "\nErrors: {}.\n", errors.join(", "));
    }
    if !cmd.notes.is_empty() {
        let _ = write!(out, "\n{}\n", cmd.notes);
    }
    let _ = write!(out, "\n```sh\n{}\n```\n", cmd.example);
}

/// The body fields with another name than their argument.
fn fields(cmd: &Command) -> String {
    let names: Vec<String> = cmd
        .args
        .iter()
        .filter_map(|a| match a.to {
            To::Body(field) if a.name.replace('-', "_") != field => {
                Some(format!("`{}` sets `{field}`", a.name))
            }
            _ => None,
        })
        .collect();
    names.join(", ")
}
