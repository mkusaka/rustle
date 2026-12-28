// Both constructors and their clone callbacks must reuse the promoted
// vtable for the same task type. Keep Arc and Rc callbacks distinct.
#![feature(local_waker)]
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::task::{LocalWake, LocalWaker, Wake, Waker};

#[derive(Default)]
struct Task(AtomicUsize);

impl Wake for Task {
    fn wake(self: Arc<Self>) {
        self.0.fetch_add(1, Ordering::Relaxed);
    }
}

impl LocalWake for Task {
    fn wake(self: Rc<Self>) {
        self.0.fetch_add(1, Ordering::Relaxed);
    }
}

macro_rules! check {
    ($ptr:ident, $waker:ident) => {{
        let task = $ptr::new(Task::default());
        let waker = $waker::from(task.clone());
        let clone = waker.clone();
        assert!(clone.will_wake(&waker) && waker.will_wake(&clone));
        assert!(!clone.will_wake(&$waker::from($ptr::new(Task::default()))));
        assert_eq!($ptr::strong_count(&task), 3);
        clone.wake();
        waker.wake_by_ref();
        assert_eq!(task.0.load(Ordering::Relaxed), 2);
        drop(waker);
        assert_eq!($ptr::strong_count(&task), 1);
    }};
}

fn main() {
    check!(Arc, Waker);
    check!(Rc, LocalWaker);
}
