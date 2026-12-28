//! Listen for workspace changes. Cargo still decides which units need rebuilding.
use super::Result;
use rustix::{
    event::{PollFd, PollFlags, poll},
    fd::OwnedFd,
    fs::inotify::{self, CreateFlags, WatchFlags},
};
use std::{
    fs, io,
    path::{Path, PathBuf},
    process::Command,
    thread,
    time::Duration,
};

fn subscribe(root: &Path, exclude: &[PathBuf]) -> io::Result<OwnedFd> {
    let fd = inotify::init(CreateFlags::CLOEXEC)?;
    let mut pending = vec![root.to_owned()];
    while let Some(dir) = pending.pop() {
        let flags = WatchFlags::CLOSE_WRITE
            | WatchFlags::MOVE
            | WatchFlags::CREATE
            | WatchFlags::DELETE
            | WatchFlags::DELETE_SELF
            | WatchFlags::MOVE_SELF
            | WatchFlags::ONLYDIR
            | WatchFlags::DONT_FOLLOW;
        if let Err(e) = inotify::add_watch(&fd, &dir, flags) {
            if e == rustix::io::Errno::NOENT && dir != root {
                continue;
            }
            return Err(e.into());
        }
        for item in fs::read_dir(dir)? {
            let item = item?;
            if item.file_type()?.is_dir()
                && item.file_name() != ".git"
                && item.file_name() != "target"
                && !exclude.contains(&item.path())
            {
                pending.push(item.path());
            }
        }
    }
    Ok(fd)
}

pub fn build(cmd: &mut Command, root: &Path, exclude: &[PathBuf]) -> Result<()> {
    loop {
        // Subscribe before building so writes during a build stay queued. Renew
        // the directory set each time to include new and renamed subtrees.
        let fd = match subscribe(root, exclude) {
            Ok(fd) => fd,
            Err(err) => {
                eprintln!("rustle: workspace events unavailable ({err}), falling back to polling");
                return Ok(());
            }
        };
        if !cmd.status()?.success() {
            eprintln!("rustle: build failed, waiting for edits");
        }
        let mut events = [PollFd::new(&fd, PollFlags::IN)];
        while let Err(e) = poll(&mut events, None) {
            if e != rustix::io::Errno::INTR {
                return Err(e.into());
            }
        }
        // One build per burst. A queue overflow also triggers a full Cargo check.
        thread::sleep(Duration::from_millis(15));
    }
}
