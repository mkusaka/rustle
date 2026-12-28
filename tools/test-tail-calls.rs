#![feature(explicit_tail_calls)]
#![allow(incomplete_features)]

#[inline(never)]
fn swap<T>(a: T, b: T, n: usize) -> (T, T) {
    if n == 0 {
        return (a, b);
    }
    become swap(b, a, n - 1)
}

fn main() {
    let n = std::hint::black_box(100_001);
    assert_eq!(swap(1, 2, n), (2, 1));
    assert_eq!(swap([1u64; 8], [2; 8], n), ([2; 8], [1; 8]));
    let (a, b) = swap(String::from("a"), String::from("b"), n);
    assert_eq!((a.as_str(), b.as_str()), ("b", "a"));
}
