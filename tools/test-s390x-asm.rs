//! Check the same facility-list query used by std_detect on s390x.
use std::arch::asm;

fn main() {
    let mut facilities = [0_u64; 4];
    unsafe {
        asm!(
            "stfle 0({})",
            in(reg_addr) facilities.as_mut_ptr(),
            inout("r0") facilities.len() as u64 - 1 => _,
            options(nostack),
        );
    }
    assert_ne!(facilities[0], 0);
    println!("{facilities:x?}");

    macro_rules! narrow {
        ($value:expr) => {{
            let mut n = $value;
            unsafe { asm!("aghi {n}, 1", n = inout(reg) n, options(nostack)) }
            assert_eq!(n, $value.wrapping_add(1));
        }};
    }
    narrow!(0xff_u8);
    narrow!(0x73ff_u16);
    narrow!(0xfedc_ba98_u32);
    narrow!(0xffff_ffff_ffff_ffff_u64);

    let mut x = 1.25_f32;
    let mut y = 1.125_f64;
    unsafe {
        asm!("aebr %f8, %f8", "adbr %f9, %f9", inout("f8") x, inout("f9") y, options(nostack));
    }
    assert_eq!((x, y), (2.5, 2.25));
}
