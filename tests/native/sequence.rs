//! Integration test example. Dev dependencies: proptest (std) and serde_json.
use proptest::collection::vec;
use proptest::test_runner::{Config, RngSeed, TestError, TestRunner};
use std::collections::{BTreeMap, HashSet};

mod support;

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
    let meter = support::Meter::new(limit);
    // The generator builds only non-empty sequences, so no case is discarded before judgement.
    let outcome = runner.run(&vec(0u8..4, 1..=limit), |keys| {
        meter.start();
        let mut seen = HashSet::new();
        let (mut duplicate, mut retry, mut length) = (false, false, 0);
        meter.prepared();
        let valid = keys.iter().enumerate().all(|(index, key)| {
            let first = !keys[..index].contains(key);
            duplicate |= !first;
            retry |= index > 0 && keys[index - 1] == *key;
            length = index + 1;
            seen.insert(*key) == first
        });
        meter.judged(valid, length, BTreeMap::from([("duplicate", duplicate), ("retry", retry)]));
        proptest::prop_assert!(valid);
        Ok(())
    });
    let (replay, not_run) = match &outcome {
        Err(TestError::Fail(_, minimal)) => {
            (Some(format!("repeated_insert seed={seed} minimal={minimal:?}")), None)
        }
        Err(TestError::Abort(reason)) => (None, Some(reason.to_string())),
        Ok(()) => (None, None),
    };
    let aborted = not_run.is_some();
    // Under the adapter, an aborted run is not_run rather than a property violation.
    if meter.write(replay, not_run) && aborted {
        return;
    }
    if let Err(error) = outcome {
        // Preserve proptest's distinction between a failed assertion and a generator panic.
        panic!("{error}");
    }
}
