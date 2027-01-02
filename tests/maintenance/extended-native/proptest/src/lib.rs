#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    // A tenth of the price. The contract caps it at 50, and the table of discount levels has an entry for each.
    fn discount(price: usize) -> usize {
        price / 10
    }

    const LEVELS: [usize; 51] = [0; 51];

    proptest! {
        #![proptest_config(ProptestConfig { cases: 100, max_global_rejects: 50, ..ProptestConfig::default() })]

        #[test]
        fn passes(price in 0usize..1000) {
            prop_assert!(discount(price) <= price);
        }

        #[test]
        fn violated(price in 0usize..1000) {
            prop_assert!(discount(price) <= 50);
        }

        #[test]
        fn violated_with_message(price in 0usize..1000) {
            prop_assert!(discount(price) <= 50, "discount {} exceeds 50", discount(price));
        }

        #[test]
        fn crashes(price in 0usize..1000) {
            prop_assert_eq!(LEVELS[discount(price)], 0);
        }

        #[test]
        fn starved(price in 0usize..1000) {
            prop_assume!(price > 999);
        }
    }
}
