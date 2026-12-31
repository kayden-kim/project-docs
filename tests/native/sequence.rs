//! Integration test example. Dev dependencies: proptest (std) and serde_json.
use proptest::collection::vec;
use proptest::test_runner::{Config, RngSeed, TestCaseError, TestError, TestRunner};
use serde_json::json;
use std::cell::Cell;
use std::collections::HashSet;
use std::env;
use std::fs::File;
use std::path::PathBuf;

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
    let rejected = Cell::new(0);
    let duplicates = Cell::new(0);
    let longest = Cell::new(0);
    let shrinking = Cell::new(false);
    let outcome = runner.run(&vec(0u8..4, 0..=limit), |keys| {
        if keys.is_empty() {
            if !shrinking.get() {
                rejected.set(rejected.get() + 1);
            }
            return Err(TestCaseError::reject("empty sequence"));
        }
        let mut seen = HashSet::new();
        let mut duplicate = false;
        let mut length = 0;
        let valid = keys.iter().enumerate().all(|(index, key)| {
            let first = !keys[..index].contains(key);
            duplicate |= !first;
            length = index + 1;
            seen.insert(*key) == first
        });
        // Include the original counterexample and only the prefix actually executed.
        if !shrinking.get() {
            cases.set(cases.get() + 1);
            duplicates.set(duplicates.get() + u32::from(duplicate));
            longest.set(longest.get().max(length));
        }
        if !valid {
            shrinking.set(true);
        }
        proptest::prop_assert!(valid);
        Ok(())
    });
    if let Some(dir) = env::var_os("FORMAL_PARTS") {
        let mut part = json!({"workload": {
            "cases": cases.get(), "rejected": rejected.get(), "class_hits": {"duplicate": duplicates.get()},
            "sequence_limit": limit, "max_sequence": longest.get()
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
