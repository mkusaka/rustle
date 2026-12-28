extern crate proc_macro;
#[test]
fn storage() {
    let mut values = vec![Box::new(11)];
    values.push(Box::new(31));
    assert_eq!(values.iter().map(|v| **v).sum::<u32>(), 42);
}
#[test]
#[should_panic(expected = "expected panic")]
fn expected_panic() {
    panic!("expected panic");
}
#[test]
#[cfg(panic = "unwind")]
fn catches_panics() {
    struct Guard<'a>(&'a mut bool);
    impl Drop for Guard<'_> {
        fn drop(&mut self) {
            *self.0 = true;
        }
    }
    let mut dropped = false;
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let _guard = Guard(&mut dropped);
        panic!("caught");
    }));
    assert!(dropped && result.is_err());
}
