use std::sync::atomic::{AtomicUsize, Ordering};
static DROPS: AtomicUsize = AtomicUsize::new(0);
struct Guard;
impl Drop for Guard {
    fn drop(&mut self) {
        DROPS.fetch_add(1, Ordering::SeqCst);
    }
}
#[inline(never)]
fn recurse(n: usize) {
    let _guard = Guard;
    if n == 0 {
        std::panic::panic_any(42usize)
    }
    recurse(n - 1);
}
fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let res = std::panic::catch_unwind(|| recurse(12)).unwrap_err();
    assert_eq!(res.downcast_ref::<usize>(), Some(&42));
    assert_eq!(DROPS.load(Ordering::SeqCst), 13);
    let err = std::thread::spawn(|| recurse(3)).join().unwrap_err();
    assert_eq!(err.downcast_ref::<usize>(), Some(&42));
    assert_eq!(DROPS.load(Ordering::SeqCst), 17);
    println!("ok");
}
