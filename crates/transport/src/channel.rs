//! A private bidirectional channel with the same framing as rustle.daemon.
use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::fs::{CWD, Mode, OFlags, mkfifoat, open};
use rustix::process::getuid;
use serde_json::Value;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::os::unix::fs::{FileTypeExt, MetadataExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::Duration;
use tempfile::TempDir;

const LIMIT: usize = 64 << 20;
const TIMEOUT: Duration = Duration::from_secs(300);

pub struct Pipe(File);

impl Pipe {
    pub fn open(path: &Path, flags: OFlags) -> io::Result<Self> {
        let fd = open(
            path,
            flags | OFlags::NONBLOCK | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )?;
        let file = File::from(fd);
        let meta = file.metadata()?;
        if !meta.file_type().is_fifo() || meta.uid() != getuid().as_raw() {
            return Err(io::Error::other("invalid daemon FIFO"));
        }
        Ok(Self(file))
    }

    fn wait(&self, flags: PollFlags) -> io::Result<()> {
        let mut fds = [PollFd::new(&self.0, flags)];
        let timeout = Timespec {
            tv_sec: TIMEOUT.as_secs() as i64,
            tv_nsec: 0,
        };
        if poll(&mut fds, Some(&timeout))? == 0 {
            return Err(io::Error::from(io::ErrorKind::TimedOut));
        }
        Ok(())
    }
}

impl Read for Pipe {
    fn read(&mut self, dst: &mut [u8]) -> io::Result<usize> {
        self.wait(PollFlags::IN)?;
        self.0.read(dst)
    }
}
impl Write for Pipe {
    fn write(&mut self, src: &[u8]) -> io::Result<usize> {
        self.wait(PollFlags::OUT)?;
        self.0.write(src)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

pub struct Channel {
    reader: Box<dyn Read>,
    writer: Box<dyn Write>,
    _ticket: Option<TempDir>,
}

impl Channel {
    pub fn connect(path: &Path) -> io::Result<Self> {
        let parent = path
            .parent()
            .ok_or_else(|| io::Error::other("missing socket directory"))?;
        let meta = parent.symlink_metadata()?;
        if !meta.is_dir() || meta.uid() != getuid().as_raw() || meta.mode() & 0o077 != 0 {
            return Err(io::Error::other("Rustle needs a private socket directory"));
        }
        let ty = path.symlink_metadata()?.file_type();
        if ty.is_socket() {
            let stream = UnixStream::connect(path)?;
            stream.set_read_timeout(Some(TIMEOUT))?;
            stream.set_write_timeout(Some(TIMEOUT))?;
            return Ok(Self {
                reader: Box::new(stream.try_clone()?),
                writer: Box::new(stream),
                _ticket: None,
            });
        }
        if !ty.is_fifo() {
            return Err(io::Error::other("invalid Rustle endpoint"));
        }
        // A unique pair of pipes per request. Keep a read end open on "in"
        // until the server has opened its end of the pipe.
        let ticket = tempfile::Builder::new()
            .prefix("rustle-")
            .permissions(fs::Permissions::from_mode(0o700))
            .tempdir_in(parent)?;
        let input = ticket.path().join("in");
        let output = ticket.path().join("out");
        for name in [&input, &output] {
            mkfifoat(CWD, name, Mode::RUSR | Mode::WUSR)?;
        }
        let reader = Pipe::open(&output, OFlags::RDONLY)?;
        let writer = Pipe::open(&input, OFlags::RDWR)?;
        let mut listener = Pipe::open(path, OFlags::WRONLY)?;
        let mut name = ticket
            .path()
            .file_name()
            .unwrap()
            .as_encoded_bytes()
            .to_vec();
        name.push(b'\n');
        listener.write_all(&name)?;
        Ok(Self {
            reader: Box::new(reader),
            writer: Box::new(writer),
            _ticket: Some(ticket),
        })
    }

    pub fn exchange(&mut self, request: Value) -> io::Result<Value> {
        // Send header and payload together. On a FIFO each write also
        // requires a poll and can wake a reader waiting for the payload.
        let mut packet = Vec::with_capacity(128);
        packet.extend_from_slice(&[0; 4]);
        serde_json::to_writer(&mut packet, &request)?;
        let size = packet.len() - 4;
        if size > LIMIT {
            return Err(io::Error::other("Rustle request too large"));
        }
        packet[..4].copy_from_slice(&(size as u32).to_be_bytes());
        self.writer.write_all(&packet)?;
        self.writer.flush()?;
        receive(&mut self.reader)
    }
}

fn receive(mut reader: impl Read) -> io::Result<Value> {
    let mut header = [0; 4];
    reader.read_exact(&mut header)?;
    let size = u32::from_be_bytes(header) as usize;
    if !(1..=LIMIT).contains(&size) {
        return Err(io::Error::other("invalid Rustle frame length"));
    }
    let mut payload = vec![0; size];
    reader.read_exact(&mut payload)?;
    let response: Value = serde_json::from_slice(&payload)?;
    if response["v"] != 1 {
        return Err(io::Error::other("unsupported Rustle protocol"));
    }
    if let Some(error) = response.get("error") {
        return Err(io::Error::other(
            error.as_str().unwrap_or("daemon failed").to_owned(),
        ));
    }
    Ok(response)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exchange_writes_one_complete_frame() {
        struct CheckFrame;
        impl Write for CheckFrame {
            fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
                assert_eq!(receive(buf)?, serde_json::json!({"v":1,"message":"修正"}));
                Ok(buf.len())
            }
            fn flush(&mut self) -> io::Result<()> {
                Ok(())
            }
        }
        let mut channel = Channel {
            reader: Box::new(&b"\0\0\0\x07{\"v\":1}"[..]),
            writer: Box::new(CheckFrame),
            _ticket: None,
        };
        let reply = channel
            .exchange(serde_json::json!({"v":1,"message":"修正"}))
            .unwrap();
        assert_eq!(reply["v"], 1);
    }

    #[test]
    fn reject_bad_frames() {
        for header in [0, LIMIT as u32 + 1, 8] {
            assert!(receive(&header.to_be_bytes()[..]).is_err());
        }
        for payload in [r#"{"v":2}"#, r#"{"v":1,"error":"failed"}"#, "not JSON"] {
            let frame = [
                &(payload.len() as u32).to_be_bytes()[..],
                payload.as_bytes(),
            ]
            .concat();
            assert!(receive(&frame[..]).is_err());
        }
    }
}
