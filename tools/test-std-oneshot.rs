#![feature(oneshot_channel)]

use std::sync::mpsc;
use std::sync::oneshot::{self, RecvTimeoutError};
use std::thread;
use std::time::Duration;

#[test]
fn rustle_oneshot_timeout_then_send() {
    let (sender, receiver) = oneshot::channel();
    let (release, gate) = mpsc::sync_channel(0);
    let worker = thread::spawn(move || {
        gate.recv().unwrap();
        sender.send(99u128).unwrap();
    });

    // No send is possible until recv_timeout returns the receiver.
    let Err(RecvTimeoutError::Timeout(mut receiver)) = receiver.recv_timeout(Duration::ZERO) else {
        panic!("expected timeout before send")
    };
    release.send(()).unwrap();

    // The suite has an outer timeout. Do not require the sender to be
    // scheduled within any particular recv_timeout interval.
    loop {
        match receiver.recv_timeout(Duration::from_millis(100)) {
            Ok(value) => {
                assert_eq!(value, 99);
                break;
            }
            Err(RecvTimeoutError::Timeout(recovered)) => receiver = recovered,
            Err(RecvTimeoutError::Disconnected) => panic!("sender disconnected"),
        }
    }
    worker.join().unwrap();
}
