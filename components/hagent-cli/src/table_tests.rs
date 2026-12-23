//! The checks of the table itself: each name in a text exists, and
//! `docs/hagent-cli.md` agrees with the table.

use std::collections::HashSet;
use std::{env, fs, path::Path};

use crate::args::{Parsed, parse};
use crate::help;
use crate::reference::reference;
use crate::table::{CODES, COMMANDS, EXITS, NOUNS, To, find};

/// The words of a shell line: only quotes, no other syntax.
fn words(line: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut word: Option<String> = None;
    let mut quote = None;
    for c in line.chars() {
        match (quote, c) {
            (Some(q), _) if c == q => quote = None,
            (None, '\'' | '"') => {
                quote = Some(c);
                word.get_or_insert_default();
            }
            (None, ' ') => out.extend(word.take()),
            _ => word.get_or_insert_default().push(c),
        }
    }
    out.extend(word);
    out
}

#[test]
fn each_example_is_a_valid_command() {
    for cmd in COMMANDS {
        let line = cmd.example.lines().last().unwrap();
        let at = line.find("hagent-cli ").expect(cmd.example);
        let line = line[at + "hagent-cli ".len()..]
            .split(" | ")
            .next()
            .unwrap();
        let line = line
            .split(" > ")
            .next()
            .unwrap()
            .split(" < ")
            .next()
            .unwrap();
        // A dash reads stdin, and the test has none.
        let line: Vec<String> = words(line)
            .into_iter()
            .map(|w| if w == "-" { "{}".to_owned() } else { w })
            .collect();
        match parse(&line) {
            Ok(Parsed::Command(args)) => assert_eq!(args.cmd.name(), cmd.name(), "{line:?}"),
            Ok(Parsed::Help(..)) => panic!("{line:?} is help"),
            Err(failure) => panic!("{line:?}: {}", failure.text()),
        }
    }
}

#[test]
fn each_command_in_a_text_exists() {
    let texts = COMMANDS
        .iter()
        .flat_map(|c| [c.notes, c.check, c.about])
        .chain(COMMANDS.iter().flat_map(|c| c.args.iter().map(|a| a.help)))
        .chain(CODES.iter().map(|c| c.next));
    for text in texts {
        for part in text.split("hagent-cli ").skip(1) {
            let mut words = part
                .split(|c: char| !(c.is_alphanumeric() || c == '-'))
                .filter(|w| !w.is_empty());
            let noun = words.next().unwrap_or("");
            let verb = words.next().unwrap_or("");
            let good = noun == "help" || find(noun, verb).is_some() || find(noun, "").is_some();
            assert!(good, "hagent-cli {noun} {verb} in {text:?}");
        }
    }
}

#[test]
fn the_table_is_whole() {
    let mut names = HashSet::new();
    for cmd in COMMANDS {
        let name = cmd.name();
        assert!(names.insert(name.clone()), "{name} is there two times");
        assert!(NOUNS.iter().any(|(n, _)| *n == cmd.noun), "{name}");
        assert!(!cmd.about.is_empty() && !cmd.routes.is_empty(), "{name}");
        for code in cmd.errors {
            assert!(CODES.iter().any(|c| c.name == *code), "{name}: {code}");
        }
        let route = cmd.path.unwrap_or(cmd.routes[0]);
        let mut flags = HashSet::from(["json", "timeout", "help", "body"]);
        for arg in cmd.args {
            assert!(
                arg.positional || flags.insert(arg.name),
                "{name} {}",
                arg.name
            );
            if arg.to == To::Path {
                assert!(
                    route.contains(&format!("<{}>", arg.name)),
                    "{name} {}",
                    arg.name
                );
            }
        }
    }
    for code in CODES {
        assert!(EXITS.iter().any(|(e, _)| *e == code.exit), "{}", code.name);
    }
}

#[test]
fn the_first_screen_is_short() {
    let screen = help::help(&[], false).unwrap();
    assert!(screen.lines().count() <= 50, "{}", screen.lines().count());
    assert!(screen.lines().all(|l| l.chars().count() <= 80));
    assert!(screen.contains("hagent-cli help --all"));
    let all = help::help(&[], true).unwrap();
    assert_eq!(all.lines().count(), COMMANDS.len());
}

#[test]
fn the_reference_is_current() {
    let file = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../docs/hagent-cli.md");
    let want = reference();
    if env::var_os("HAGENT_CLI_WRITE_DOCS").is_some() {
        fs::write(&file, &want).unwrap();
    }
    let have = fs::read_to_string(&file).unwrap_or_default();
    assert!(
        have == want,
        "docs/hagent-cli.md is old: HAGENT_CLI_WRITE_DOCS=1 cargo test reference"
    );
}
