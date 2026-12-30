use std::{cell::Cell, thread};
thread_local! { static LOCAL: Cell<u64> = const { Cell::new(7) }; }
fn main() {
    let mut v: Vec<_> = (0..10).rev().map(|n| 1_u64.rotate_left(n)).collect();
    v.sort_unstable();
    let total: u64 = v.into_iter().sum();
    LOCAL.set(total);
    let other = thread::spawn(|| {
        let before = LOCAL.get();
        LOCAL.set(23);
        (before, LOCAL.get())
    })
    .join()
    .unwrap();
    assert_eq!(other, (7, 23));
    let n = LOCAL.get();
    assert_eq!(n, 1023);
    println!("{} {n} {other:?}", std::env::consts::ARCH);
}

#[test]
fn thread_local_data() {
    main();
}

#[cfg(panic = "unwind")]
#[test]
fn unwind_and_drop() {
    use std::panic::{AssertUnwindSafe, catch_unwind};
    struct Guard<'a>(&'a Cell<u32>);
    impl Drop for Guard<'_> {
        fn drop(&mut self) {
            self.0.set(self.0.get() + 1);
        }
    }
    let dropped = Cell::new(0);
    let result = catch_unwind(AssertUnwindSafe(|| {
        let _guard = Guard(&dropped);
        panic!("expected");
    }));
    assert!(result.is_err());
    assert_eq!(dropped.get(), 1);
}
