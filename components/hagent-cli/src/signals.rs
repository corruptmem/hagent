//! SIGINT and SIGTERM for the commands that wait: a signal closes the
//! connection, so the blocked read ends.

use std::io;
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, AtomicI32, Ordering};
use std::thread;

use signal_hook::consts::{SIGINT, SIGTERM};
use signal_hook::iterator::Signals;

use crate::error::Failure;
use crate::http::Conn;

static SIGNAL: AtomicI32 = AtomicI32::new(0);
/// The answer started to come: read it to its end.
static KEEP: AtomicBool = AtomicBool::new(false);
static OPEN: Mutex<Option<Conn>> = Mutex::new(None);

/// Take over the two signals. `wake` runs in the thread of the signals.
pub fn listen(wake: impl Fn() + Send + 'static) -> io::Result<()> {
    let mut signals = Signals::new([SIGINT, SIGTERM])?;
    thread::spawn(move || {
        for signal in signals.forever() {
            SIGNAL.store(signal, Ordering::SeqCst);
            close();
            wake();
        }
    });
    Ok(())
}

fn close() {
    if KEEP.load(Ordering::SeqCst) {
        return;
    }
    if let Ok(guard) = OPEN.lock()
        && let Some(conn) = guard.as_ref()
    {
        conn.close();
    }
}

/// Close `conn` at a signal, also at one that came before this call.
pub fn watch(conn: &Conn) -> io::Result<()> {
    let copy = conn.try_clone()?;
    if let Ok(mut guard) = OPEN.lock() {
        *guard = Some(copy);
    }
    if signal().is_some() {
        close();
    }
    Ok(())
}

/// From now on, a signal does not close the connection.
pub fn keep() {
    KEEP.store(true, Ordering::SeqCst);
}

/// The failure of a command that a signal ended before its answer.
pub fn stopped(signal: i32) -> Failure {
    let mut failure = Failure::new("signal", "a signal ended the program before the answer");
    failure.exit = 128 + u8::try_from(signal).unwrap_or(0);
    failure
}

/// The signal that came, if one came.
pub fn signal() -> Option<i32> {
    match SIGNAL.load(Ordering::SeqCst) {
        0 => None,
        found => Some(found),
    }
}
