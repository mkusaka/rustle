# Rustle

Experimental x86-64 Linux code generation for a subset of Rust using Rattle.
The project targets Cargo and Astral Ohm. Rustle is research software.
Generated programs are unproved. Do not use it with untrusted inputs or in production.

The first milestone is a no_std function returning an exit status. Later milestones
cover Cargo integration, cross-crate calls, resident compilation and executable
updates. Compatibility is tracked per toolchain.
