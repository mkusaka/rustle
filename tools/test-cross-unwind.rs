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
    check_async();
    check_scoped();
    println!("ok");
}

thread_local! {
    static TRACE: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

struct Step(usize);
impl Drop for Step {
    fn drop(&mut self) {
        TRACE.set(TRACE.get() * 10 + self.0);
    }
}

async fn nested() {
    let _outer = Step(1);
    async {
        let _inner = Step(2);
        let mut resumed = false;
        std::future::poll_fn(|cx| {
            if std::mem::replace(&mut resumed, true) {
                std::task::Poll::Ready(())
            } else {
                cx.waker().wake_by_ref();
                std::task::Poll::Pending
            }
        }).await;
        let _active = Step(3);
        std::panic::panic_any(String::from("resumed"));
    }.await;
}

fn check_async() {
    use std::future::Future;
    use std::pin::Pin;
    use std::task::{Context, Waker};
    let mut cx = Context::from_waker(Waker::noop());
    for resume in [false, true] {
        let mut task: Pin<Box<dyn Future<Output = ()>>> = Box::pin(nested());
        assert!(task.as_mut().poll(&mut cx).is_pending());
        assert_eq!(TRACE.get(), 0);
        if resume {
            let panic = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                std::hint::black_box(task.as_mut()).poll(&mut cx)
            })).unwrap_err();
            assert_eq!(*panic.downcast::<String>().unwrap(), "resumed");
        }
        drop(task);
        assert_eq!(TRACE.replace(0), if resume { 321 } else { 21 });
    }
}

fn check_scoped() {
    let mut items: Vec<_> = (0..9).collect();
    std::thread::scope(|scope| {
        let child = scope.spawn(|| {
            let _guard = Guard;
            items.retain_mut(|x| {
                if *x == 5 {
                    std::panic::panic_any(*x);
                }
                *x += 10;
                *x % 2 == 0
            });
        });
        assert_eq!(*child.join().unwrap_err().downcast::<i32>().unwrap(), 5);
    });
    assert_eq!(items, [10, 12, 14, 5, 6, 7, 8]);
    assert_eq!(DROPS.load(Ordering::SeqCst), 18);
}
