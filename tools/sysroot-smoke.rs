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

#[cfg(rustle_unit_bytewise_eq)]
#[test]
fn maximal_unit_slices() {
    let mut left: &[()] = &[(); usize::MAX];
    let right: &[()] = &[(); usize::MAX];
    assert!(left == right);
    assert!(left != &right[1..]);
    assert!(left.split_off(usize::MAX..).unwrap().is_empty());
    assert!(left == right);
    let mut writable: &mut [()] = &mut [(); usize::MAX];
    assert!(writable.split_off_mut(..usize::MAX).unwrap() == right);
    assert!(writable.is_empty());
    assert!([(); 8] == [(); 8]);
}

#[test]
fn custom_zero_sized_equality() {
    struct NeverEqual;
    impl PartialEq for NeverEqual {
        fn eq(&self, _: &Self) -> bool {
            false
        }
    }
    let values: &[NeverEqual] = &[NeverEqual, NeverEqual];
    assert!(values != &[NeverEqual, NeverEqual][..]);
}
