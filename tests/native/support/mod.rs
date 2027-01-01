//! Measures property cases; the test owns its inputs, expectations and verdicts. Needs serde_json.
//!
//! Make one `Meter` per test and worker. Each case is `start()`, build the product state, `prepared()`,
//! judge, `judged(..)`; a discarded input calls `reject()`. Call `start()` once the input is ready; a test
//! that draws its input inside the case calls `start()` before it and `generated()` after it. Counting
//! stops at the first case that fails or panics: what follows is shrinking or replay.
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
    generation: Duration,
    split: u64, // Judged cases that timed their generation apart.
    judging: Duration,
    started: Instant,
    generated: Option<Instant>,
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
                generation: Duration::ZERO,
                split: 0,
                judging: Duration::ZERO,
                started: now,
                generated: None,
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
        state.generated = None;
        state.started = Instant::now();
        state.ready = state.started;
    }

    /// Ends the input generation of the current case; setup starts here.
    pub fn generated(&self) {
        let now = Instant::now();
        let state = &mut *self.state.borrow_mut();
        state.generated = Some(now);
        state.ready = now;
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
            let mut begin = state.started;
            if let Some(generated) = state.generated {
                state.generation += generated - begin;
                state.split += 1;
                begin = generated;
            }
            state.setup += state.ready - begin;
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
        // An incomplete generation total is left out; setup never includes it.
        if state.cases > 0 && state.split == state.cases {
            part["workload"]["generation_ns"] = json!(state.generation.as_nanos() as u64);
        }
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
