use std::io::{self, Read, Write};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mask: u8 = std::env::args()
        .nth(1)
        .ok_or("expected a decimal mask")?
        .parse()?;
    let mut bytes = Vec::new();
    io::stdin().read_to_end(&mut bytes)?;
    byte_filter::apply(&mut bytes, mask);
    io::stdout().write_all(&bytes)?;
    Ok(())
}
