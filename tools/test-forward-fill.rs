use std::hint::black_box;
use std::thread;

const SIZE: usize = 128 * 1024;

#[inline(never)]
fn heap_zeroed() -> Vec<[u8; SIZE]> {
    vec![unsafe { std::mem::zeroed() }]
}

#[inline(never)]
fn escaped() {
    let mut array = [0u8; 8192];
    let p = black_box(&mut array);
    p[17] = 33;
    assert_eq!(black_box(array)[17], 33);
}

#[inline(never)]
fn partial(value: u8, count: usize) {
    let mut array = [97u8; 8192];
    assert!(count <= array.len());
    unsafe { std::ptr::write_bytes(array.as_mut_ptr(), value, count) };
    let output = black_box(array);
    assert!(output[..count].iter().all(|&v| v == value));
    assert!(output[count..].iter().all(|&v| v == 97));
}

fn main() {
    thread::Builder::new()
        .stack_size(64 * 1024)
        .spawn(|| {
            let v = heap_zeroed();
            assert_eq!(v.len(), 1);
            assert!(v[0].iter().all(|&x| x == 0));
            let _unused: [u8; SIZE] = unsafe { std::mem::zeroed() };
        })
        .unwrap()
        .join()
        .unwrap();
    escaped();
    partial(black_box(43), black_box(4096));
}
