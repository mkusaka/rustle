//! APIs stabilized in Rust 1.101, usable without feature attributes.
use std::collections::{BTreeMap, BTreeSet, BinaryHeap, LinkedList, VecDeque};
use std::ptr::NonNull;
use std::rc::Rc;
use std::sync::Arc;

const fn counts(
    list: &LinkedList<i32>,
    queue: &VecDeque<i32>,
    heap: &BinaryHeap<i32>,
    map: &BTreeMap<i32, i32>,
    set: &BTreeSet<i32>,
) -> (usize, bool) {
    (
        list.len() + queue.len() + heap.len() + map.len() + set.len(),
        list.is_empty() && queue.is_empty() && heap.is_empty() && map.is_empty() && set.is_empty(),
    )
}

const SLICE_LEN: usize = std::ptr::null::<u8>().cast_slice(7).len();
const MUT_LEN: usize = std::ptr::null_mut::<u8>().cast_slice(9).len();
const NONNULL_LEN: usize = NonNull::<u8>::dangling().cast_slice(5).len();

fn main() {
    assert_eq!((SLICE_LEN, MUT_LEN, NONNULL_LEN), (7, 9, 5));
    let mut data = [0u32, 1, 0, 2];
    let p = data.as_mut_ptr().cast::<u8>();
    assert_eq!(p.try_cast_aligned::<u32>(), Some(data.as_mut_ptr()));
    assert!(
        p.cast_const()
            .wrapping_add(1)
            .try_cast_aligned::<u32>()
            .is_none()
    );
    let ptr = NonNull::new(p).unwrap();
    assert_eq!(ptr.try_cast_aligned::<u32>(), Some(ptr.cast()));
    assert_eq!(data.split_once(|&x| x == 0), Some((&[][..], &data[1..])));
    assert_eq!(
        data.rsplit_once(|&x| x == 0),
        Some((&data[..2], &data[3..]))
    );

    let mut vec = vec![1, 2, 3];
    assert_eq!(vec.try_remove(3), None);
    assert_eq!(vec.try_remove(1), Some(2));
    let iter = vec.into_iter();
    let _allocator = iter.allocator();
    assert_eq!(iter.as_slice(), &[1, 3]);

    let mut chars = String::from("aβc").into_chars();
    assert_eq!(chars.next(), Some('a'));
    assert_eq!(chars.next_back(), Some('c'));
    assert_eq!(chars.as_str(), "β");
    assert_eq!(chars.into_string(), "β");

    let shared = Arc::new(1);
    let weak = Arc::downgrade(&shared);
    assert!(!Arc::is_unique(&shared));
    drop(weak);
    assert!(Arc::is_unique(&shared));
    let cell = Rc::new(2);
    let other = Rc::clone(&cell);
    assert!(!Rc::is_unique(&cell));
    drop(other);
    assert!(Rc::is_unique(&cell));

    assert_eq!(
        counts(
            &LinkedList::new(),
            &VecDeque::new(),
            &BinaryHeap::new(),
            &BTreeMap::new(),
            &BTreeSet::new()
        ),
        (0, true)
    );
    assert_eq!(
        counts(
            &[1].into(),
            &[2].into(),
            &[3].into(),
            &[(4, 4)].into(),
            &[5].into()
        ),
        (5, false)
    );
}
