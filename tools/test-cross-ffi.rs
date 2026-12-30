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
    #[cfg(target_arch = "s390x")]
    unsafe {
        unsafe extern "C" {
            fn c_spilled() -> u64;
        }
        assert_eq!(c_spilled(), 0xf00d12345678abcd);
    }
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

// Both register banks and two incoming stack slots hold named arguments.
#[cfg(target_arch = "s390x")]
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_spilled(
    a: i32,
    b: i32,
    c: i32,
    d: i32,
    e: i32,
    f: i32,
    g: f64,
    h: f64,
    i: f64,
    j: f64,
    k: f64,
    mut args: ...
) -> u64 {
    if [a, b, c, d, e, f] != [1, 2, 3, 4, 5, 6] || [g, h, i, j, k] != [7., 8., 9., 10., 11.] {
        return 0;
    }
    unsafe {
        if args.next_arg::<i32>() != -12 || args.next_arg::<f64>() != 13. {
            return 0;
        }
        *args.next_arg::<*const u64>()
    }
}
