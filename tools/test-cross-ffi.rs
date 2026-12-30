use std::ffi::VaList;

#[derive(Clone, Copy, Debug, PartialEq)]
#[repr(C)]
struct Record {
    a: u64,
    b: u64,
    c: u64,
}

unsafe extern "C" {
    fn c_list(seed: Record, first: f64, args: VaList<'_>) -> Record;
    fn c_send() -> Record;
    fn c_receive(seed: Record, first: f64, ...) -> Record;
}

// The input and result are both indirect. Consume enough mixed arguments to
// cross the integer and FP register boundaries before reading a signed tail.
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_receive(seed: Record, first: f64, args: ...) -> Record {
    let other = unsafe { c_list(seed, first, args.clone()) };
    let result = unsafe { rust_list(seed, first, args) };
    if result != other {
        return Record { a: 0, b: 0, c: 0 };
    }
    result
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_list(mut seed: Record, first: f64, mut args: VaList<'_>) -> Record {
    unsafe {
        seed.a += first as u64;
        for _ in 0..10 {
            seed.a = seed.a * 10 + args.next_arg::<i32>() as u64;
            seed.b = seed.b * 10 + args.next_arg::<f64>() as u64;
        }
        seed.c = seed.c.wrapping_add_signed(args.next_arg::<i32>() as i64);
        seed.c ^= args.next_arg::<u64>();
    }
    seed
}

fn main() {
    let expected = Record {
        a: 101234567890,
        b: 89876543210,
        c: 0xdeadbeef01234565,
    };
    assert_eq!(unsafe { c_send() }, expected);
    let seed = Record { a: 9, b: 8, c: 7 };
    let result = unsafe {
        c_receive(
            seed,
            1.0,
            1,
            9.0,
            2,
            8.0,
            3,
            7.0,
            4,
            6.0,
            5,
            5.0,
            6,
            4.0,
            7,
            3.0,
            8,
            2.0,
            9,
            1.0,
            0,
            0.0,
            -5,
            0xdeadbeef01234567u64,
        )
    };
    assert_eq!(result, expected);
    println!("ok");
}
