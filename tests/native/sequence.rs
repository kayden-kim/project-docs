//! Integration test example. Dev dependencies: proptest (std) and serde_json.
use proptest::collection::vec;
use proptest::test_runner::{Config, RngSeed, TestError, TestRunner};
use serde_json::json;
use std::cell::Cell;
use std::collections::HashSet;
use std::env;
use std::fs::File;
use std::path::PathBuf;
use std::time::{Duration, Instant};

#[test]
fn repeated_insert() {
    let seed = 41;
    let limit = 8;
    let mut runner = TestRunner::new(Config {
        cases: 100,
        rng_seed: RngSeed::Fixed(seed),
        failure_persistence: None,
        ..Config::default()
    });
    let cases = Cell::new(0);
    let duplicates = Cell::new(0);
    let longest = Cell::new(0);
    let setup = Cell::new(Duration::ZERO);
    let judging = Cell::new(Duration::ZERO);
    let shrinking = Cell::new(false);
    let outcome = runner.run(&vec(0u8..4, 1..=limit), |keys| {
        let start = Instant::now();
        let mut seen = HashSet::new();
        let mut duplicate = false;
        let mut length = 0;
        let ready = Instant::now();
        let valid = keys.iter().enumerate().all(|(index, key)| {
            let first = !keys[..index].contains(key);
            duplicate |= !first;
            length = index + 1;
            seen.insert(*key) == first
        });
        let judged = ready.elapsed();
        // Include the original counterexample and only the prefix actually executed.
        if !shrinking.get() {
            cases.set(cases.get() + 1);
            duplicates.set(duplicates.get() + u32::from(duplicate));
            longest.set(longest.get().max(length));
            setup.set(setup.get() + (ready - start));
            judging.set(judging.get() + judged);
        }
        if !valid {
            shrinking.set(true);
        }
        proptest::prop_assert!(valid);
        Ok(())
    });
    if let Some(dir) = env::var_os("FORMAL_PARTS") {
        // The generator builds only non-empty sequences, so no case is discarded before judgement.
        let mut part = json!({"workload": {
            "cases": cases.get(), "rejected": 0, "class_hits": {"duplicate": duplicates.get()},
            "sequence_limit": limit, "max_sequence": longest.get(),
            "setup_ns": setup.get().as_nanos() as u64, "judge_ns": judging.get().as_nanos() as u64
        }});
        match &outcome {
            Err(TestError::Fail(_, minimal)) => {
                part["replay"] = json!(format!("repeated_insert seed={seed} minimal={minimal:?}"));
            }
            Err(TestError::Abort(reason)) => part["not_run"] = json!(reason.to_string()),
            Ok(()) => {}
        }
        let file = File::create_new(PathBuf::from(dir).join("repeated_insert.json")).unwrap();
        serde_json::to_writer(file, &part).unwrap();
        if matches!(outcome, Err(TestError::Abort(_))) {
            return; // The adapter reports not_run, not a property violation.
        }
    }
    if let Err(error) = outcome {
        // Preserve proptest's distinction between a failed assertion and a generator panic.
        panic!("{error}");
    }
}
