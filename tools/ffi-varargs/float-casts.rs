#![no_std]
#![feature(f16, f128)]

macro_rules! casts {
    ($float:ty, $bits:ty, $signed:ident, $unsigned:ident) => {
        #[unsafe(no_mangle)]
        pub extern "C" fn $signed(bits: $bits) -> i128 {
            <$float>::from_bits(bits) as i128
        }

        #[unsafe(no_mangle)]
        pub extern "C" fn $unsigned(bits: $bits) -> u128 {
            <$float>::from_bits(bits) as u128
        }
    };
}

casts!(f16, u16, signed16, unsigned16);
casts!(f32, u32, signed32, unsigned32);
casts!(f64, u64, signed64, unsigned64);
casts!(f128, u128, signed128, unsigned128);
