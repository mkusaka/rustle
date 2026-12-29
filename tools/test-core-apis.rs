//! Public APIs from Rust 1.101. Deliberately built without feature gates.
use std::fmt::{self, NumBuffer};
use std::num::NonZero;

struct Example;

impl fmt::Debug for Example {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("S")
            .field_with("x", |f| f.write_str("1"))
            .finish()?;
        f.debug_tuple("T")
            .field_with(|f| f.write_str("2"))
            .finish()?;
        f.debug_list().entry_with(|f| f.write_str("3")).finish()?;
        f.debug_set().entry_with(|f| f.write_str("4")).finish()?;
        f.debug_map()
            .key_with(|f| f.write_str("5"))
            .value_with(|f| f.write_str("6"))
            .finish()
    }
}

fn sync_and_ffi() {
    use std::cell::Cell;
    use std::ffi::CStr;
    use std::pin::Pin;
    use std::sync::SyncView;

    const VALUE: u8 = SyncView::new(7u8).into_inner();
    assert_eq!(VALUE, 7);
    fn require_sync<T: Sync>(_: &T) {}
    let mut inner = Cell::new(5);
    let wrapped = SyncView::from_mut(&mut inner);
    require_sync(wrapped);
    wrapped.as_mut().set(9);
    assert_eq!(inner.get(), 9);

    let mut number = 4u16;
    let mut view = SyncView::from_pin_mut(Pin::new(&mut number));
    *view.as_mut().as_pin_mut().get_mut() += 1;
    assert_eq!(*view.as_ref().as_pin_ref(), 5);

    let display: std::ffi::c_str::Display<'_> = c"hello".display();
    assert_eq!(display.to_string(), "hello");
    let bad = CStr::from_bytes_with_nul(b"x\xffy\0").unwrap();
    assert_eq!(bad.display().to_string(), "x\u{fffd}y");
}

fn main() {
    sync_and_ffi();
    let ok: Result<String, !> = Ok(String::from("value"));
    let err: Result<!, String> = Err(String::from("error"));
    assert_eq!(ok.into_ok(), "value");
    assert_eq!(err.into_err(), "error");
    assert_eq!(format!("{Example:?}"), "S { x: 1 }T(2)[3]{4}{5: 6}");
    let mut buffer = NumBuffer::<i64>::default();
    assert_eq!(i64::MIN.format_into(&mut buffer), "-9223372036854775808");
    assert_eq!(0i64.format_into(&mut buffer), "0");

    let x = std::hint::black_box(-7i32);
    let nz: &NonZero<i32> = (&x).try_into().unwrap();
    let primitive: &i32 = nz.into();
    assert!(std::ptr::eq(primitive, &x));
    assert!(<&NonZero<u128>>::try_from(&0u128).is_err());
    assert!(<&NonZero<char>>::try_from(&'\0').is_err());
    assert_eq!(<&NonZero<char>>::try_from(&'λ').unwrap().get(), 'λ');

    let values = std::hint::black_box([1i16, -2, 3]);
    let slice: &[NonZero<i16>] = values.as_slice().try_into().unwrap();
    assert_eq!(slice.as_ptr().cast::<i16>(), values.as_ptr());
    assert_eq!(slice[1].get(), -2);
    assert!(<&[NonZero<i16>]>::try_from(&[1i16, 0, 3][..]).is_err());
    let array: [NonZero<i16>; 3] = values.try_into().unwrap();
    let back: [i16; 3] = array.into();
    assert_eq!(back, values);
    assert!(<[NonZero<u8>; 2]>::try_from([9u8, 0]).is_err());
    let empty: [NonZero<u32>; 0] = [0u32; 0].try_into().unwrap();
    assert!(empty.is_empty());
}
