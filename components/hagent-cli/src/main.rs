//! hagent-cli: the channel of a machine as commands. See `README.md`.

mod args;
mod error;
mod help;
mod http;
mod output;
#[cfg(test)]
mod reference;
mod request;
mod run;
mod signals;
mod socket;
mod table;
#[cfg(test)]
mod table_tests;

use std::env;
use std::ffi::OsString;
use std::process::ExitCode;

use args::Parsed;
use error::{Failure, Result};

fn start() -> Result<()> {
    let words: Vec<String> = env::args_os()
        .skip(1)
        .map(OsString::into_string)
        .collect::<std::result::Result<_, _>>()
        .map_err(|_| Failure::usage("an argument is not UTF-8 text"))?;
    match args::parse(&words)? {
        Parsed::Help(names, all) => output::write(help::help(&names, all)?.as_bytes()),
        Parsed::Command(args) => run::run(&args).map_err(|e| args::hint(args.cmd, e)),
    }
}

fn main() -> ExitCode {
    match start() {
        Ok(()) => ExitCode::SUCCESS,
        Err(failure) => {
            // Also for a line that does not parse. No flag takes this word as its value,
            // so it always means what the parser reads.
            let json = env::args_os()
                .take_while(|w| w != "--")
                .any(|w| w == "--json" || w.as_encoded_bytes().starts_with(b"--json="));
            if json {
                eprintln!("{}", failure.json());
            } else {
                eprint!("{}", failure.text());
            }
            ExitCode::from(failure.exit)
        }
    }
}
