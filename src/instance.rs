#[cfg(windows)]
mod platform {
    use core::ffi::c_void;
    use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE};

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateMutexW(
            lp_mutex_attributes: *const c_void,
            b_initial_owner: i32,
            lp_name: *const u16,
        ) -> HANDLE;
    }

    pub struct Guard {
        handle: HANDLE,
    }

    impl Drop for Guard {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                unsafe {
                    CloseHandle(self.handle);
                }
            }
        }
    }

    pub fn acquire(mutex_name: &str, _unix_name: &str) -> Option<Guard> {
        let name: Vec<u16> = format!("{}\0", mutex_name).encode_utf16().collect();
        let handle = unsafe { CreateMutexW(std::ptr::null(), 1, name.as_ptr()) };
        if handle.is_null() {
            return None;
        }
        if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
            unsafe {
                CloseHandle(handle);
            }
            return None;
        }
        Some(Guard { handle })
    }
}

#[cfg(unix)]
mod platform {
    use crate::storage::config_dir;
    use std::fs::{self, File, OpenOptions};
    use std::os::unix::io::AsRawFd;

    pub struct Guard {
        _file: File,
    }

    pub fn acquire(_mutex_name: &str, unix_name: &str) -> Option<Guard> {
        let dir = config_dir();
        if fs::create_dir_all(&dir).is_err() {
            return None;
        }
        let lock_path = dir.join(unix_name);
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .truncate(false)
            .open(lock_path)
            .ok()?;
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            return None;
        }
        Some(Guard { _file: file })
    }
}

#[cfg(not(any(windows, unix)))]
mod platform {
    pub struct Guard;

    pub fn acquire(_mutex_name: &str, _unix_name: &str) -> Option<Guard> {
        Some(Guard)
    }
}

pub struct InstanceGuard {
    _inner: platform::Guard,
}

impl InstanceGuard {
    pub fn acquire() -> Option<Self> {
        platform::acquire("Local\\AgentQuotasWidgetRust", "instance.lock")
            .map(|inner| Self { _inner: inner })
    }

    pub fn acquire_gui() -> Option<Self> {
        platform::acquire("Local\\AgentQuotasWidgetRustGui", "gui.lock")
            .map(|inner| Self { _inner: inner })
    }
}

#[cfg(windows)]
pub fn focus_existing_gui_window() {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        FindWindowW, IsIconic, SetForegroundWindow, ShowWindow, SW_RESTORE, SW_SHOW,
    };
    let title: Vec<u16> = "Agent Quotas\0".encode_utf16().collect();
    unsafe {
        let hwnd = FindWindowW(std::ptr::null(), title.as_ptr());
        if !hwnd.is_null() {
            if IsIconic(hwnd) != 0 {
                ShowWindow(hwnd, SW_RESTORE);
            } else {
                ShowWindow(hwnd, SW_SHOW);
            }
            SetForegroundWindow(hwnd);
        }
    }
}

#[cfg(not(windows))]
pub fn focus_existing_gui_window() {}
