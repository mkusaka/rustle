#![no_std]
#![crate_type = "lib"]

#[unsafe(no_mangle)]
pub unsafe extern "C" fn rust_eh_personality(
    version: i32,
    actions: i32,
    class: u64,
    exception: *mut (),
    context: *mut (),
) -> u32 {
    (version + actions + class as i32 + i32::from(exception == context)) as u32
}

struct Guard;

unsafe extern "C-unwind" {
    fn may_unwind();
}
unsafe extern "C" {
    fn cleanup();
}

impl Drop for Guard {
    fn drop(&mut self) {
        unsafe { cleanup() }
    }
}

#[unsafe(no_mangle)]
pub fn foo() {
    let _guard = Guard;
    unsafe { may_unwind() }
}
