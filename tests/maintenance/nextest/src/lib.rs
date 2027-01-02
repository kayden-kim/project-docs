#[cfg(test)]
mod tests {
    use std::hint::black_box;

    #[test]
    fn passes() {}

    #[test]
    fn assertion() {
        assert_eq!(1 + 1, black_box(3));
    }

    #[test]
    fn assertion_with_message() {
        assert!(black_box(false), "negative balance");
    }

    #[test]
    fn assertion_about_an_error() {
        let parsed = "x".parse::<i32>();
        assert!(parsed.is_ok(), "index out of bounds: must accept x");
    }

    #[test]
    #[should_panic]
    fn missing_panic() {}

    #[test]
    fn unwrap_none() {
        black_box(None::<i32>).unwrap();
    }

    #[test]
    fn unwrap_err() {
        "x".parse::<i32>().unwrap();
    }

    #[test]
    fn expect_err() {
        "x".parse::<i32>().expect("count");
    }

    #[test]
    fn index() {
        let items: Vec<i32> = black_box(Vec::new());
        black_box(items[0]);
    }

    #[test]
    fn overflow() {
        black_box(black_box(255u8) + 1);
    }
}
