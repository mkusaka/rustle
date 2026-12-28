//! The strict IR exposes one mapped page per live group of owners. Their
//! addresses and capacities never escape, so logical bytes need not be
//! adjacent. Growing a vector only consumes another slot. Drop immediately
//! recycles its slots, and the last live byte releases the physical mapping.
#[derive(Default)]
pub(super) struct Arena {
    // Never recycle an id. A reference predating Drop cannot access a new
    // owner even when the same MIR local and physical slot are reused.
    buffers: Vec<Option<Vec<usize>>>,
    vacant: Vec<usize>,
    high_water: usize,
    allocation: Option<usize>,
}

impl Arena {
    pub(super) fn create(&mut self) -> usize {
        let id = self.buffers.len();
        self.buffers.push(Some(vec![]));
        id
    }

    pub(super) fn get(&self, id: usize) -> Option<&[usize]> {
        self.buffers.get(id)?.as_deref()
    }

    pub(super) fn push(&mut self, id: usize, src: usize, code: &mut Vec<String>) -> Option<()> {
        let bytes = self.buffers.get_mut(id)?.as_mut()?;
        let slot = if let Some(free) = self.vacant.pop() {
            free
        } else {
            if self.high_water == 4096 {
                return None;
            }
            if self.high_water == 0 {
                self.allocation = Some(code.len());
                code.push(String::new());
            }
            self.high_water += 1;
            self.high_water - 1
        };
        bytes.push(slot);
        code.push(format!(r#"["store",{src},{slot}]"#));
        Some(())
    }

    pub(super) fn release(&mut self, id: usize, code: &mut Vec<String>) -> Option<()> {
        let bytes = self.buffers.get_mut(id)?.take()?;
        self.vacant.extend(bytes.into_iter().rev());
        if self.high_water != 0 && self.vacant.len() == self.high_water {
            code[self.allocation.take()?] = format!(r#"["alloc",{}]"#, self.high_water);
            code.push(r#"["free"]"#.into());
            self.high_water = 0;
            self.vacant.clear();
        }
        Some(())
    }

    pub(super) fn finished(&self) -> bool {
        !self.buffers.is_empty() && self.buffers.iter().all(Option::is_none)
    }
}
