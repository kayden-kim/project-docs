//! Measures property cases; the test owns its inputs, expectations and verdicts. Needs serde_json.
//!
//! Make one `Meter` per test and worker. Each case is `start()`, build the input and product state,
//! `prepared()`, judge, `judged(..)`; a discarded input calls `reject()`. Counting stops at the first
//! case that fails or panics: what follows is shrinking or replay.
#![allow(dead_code)] // Shared by test files, and each uses the part it needs.

use serde_json::json;
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::env;
use std::fs::File;
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

struct State {
    cases: u64,
    rejected: u64,
    longest: usize,
    classes: BTreeMap<&'static str, u64>,
    setup: Duration,
    judging: Duration,
    started: Instant,
    ready: Instant,
    open: bool,
    failed: bool,
}

/// Methods take `&self` so that a `Fn` property closure can record.
pub struct Meter {
    test: String,
    limit: usize,
    state: RefCell<State>,
}

impl Meter {
    /// Call on the test's own thread: libtest names it after the test.
    pub fn new(limit: usize) -> Self {
        let now = Instant::now();
        Self {
            test: std::thread::current().name().expect("unnamed test thread").to_owned(),
            limit,
            state: RefCell::new(State {
                cases: 0,
                rejected: 0,
                longest: 0,
                classes: BTreeMap::new(),
                setup: Duration::ZERO,
                judging: Duration::ZERO,
                started: now,
                ready: now,
                open: false,
                failed: false,
            }),
        }
    }

    pub fn start(&self) {
        let state = &mut *self.state.borrow_mut();
        state.failed |= state.open; // The previous case panicked before its verdict.
        state.open = true;
        state.started = Instant::now();
        state.ready = state.started;
    }

    pub fn prepared(&self) {
        self.state.borrow_mut().ready = Instant::now();
    }

    pub fn reject(&self) {
        let state = &mut *self.state.borrow_mut();
        state.open = false;
        state.rejected += u64::from(!state.failed);
    }

    /// `steps` were executed; `classes` maps each label to whether this case belongs to it.
    pub fn judged(&self, valid: bool, steps: usize, classes: BTreeMap<&'static str, bool>) {
        let judged = Instant::now();
        let state = &mut *self.state.borrow_mut();
        state.open = false;
        if !state.failed {
            state.cases += 1;
            for (name, hit) in classes {
                *state.classes.entry(name).or_default() += u64::from(hit);
            }
            state.longest = state.longest.max(steps);
            state.setup += state.ready - state.started;
            state.judging += judged - state.ready;
        }
        state.failed |= !valid;
    }

    /// Writes this worker's batch for the adapter. A plain `cargo test` run has no FORMAL_PARTS.
    pub fn write(&self, replay: Option<String>, not_run: Option<String>) -> bool {
        let Some(dir) = env::var_os("FORMAL_PARTS") else {
            return false;
        };
        let state = self.state.borrow();
        let mut part = json!({"test_id": self.test, "workload": {
            "cases": state.cases, "rejected": state.rejected, "class_hits": state.classes,
            "sequence_limit": self.limit, "max_sequence": state.longest,
            "setup_ns": state.setup.as_nanos() as u64, "judge_ns": state.judging.as_nanos() as u64
        }});
        if let Some(replay) = replay {
            part["replay"] = json!(replay);
        }
        if let Some(reason) = not_run {
            part["not_run"] = json!(reason);
        }
        let since = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let name = format!("{}-{since}-{:p}.json", std::process::id(), self);
        let file = File::create_new(PathBuf::from(dir).join(name)).unwrap();
        serde_json::to_writer(file, &part).unwrap();
        true
    }
}
