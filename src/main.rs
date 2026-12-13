#![cfg_attr(all(target_os = "windows", not(test)), windows_subsystem = "windows")]

mod alerts;
mod gui;
mod icon;
mod instance;
mod model;
mod notify;
mod providers;
mod shortcut;
mod storage;
mod tray;

use std::process::ExitCode;

#[cfg(windows)]
fn attach_parent_console_if_needed() {
    use windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE;
    use windows_sys::Win32::System::Console::{
        AttachConsole, GetStdHandle, ATTACH_PARENT_PROCESS, STD_OUTPUT_HANDLE,
    };

    unsafe {
        let handle = GetStdHandle(STD_OUTPUT_HANDLE);
        if handle.is_null() || handle == INVALID_HANDLE_VALUE {
            let _ = AttachConsole(ATTACH_PARENT_PROCESS);
        }
    }
}

#[cfg(not(windows))]
fn attach_parent_console_if_needed() {}

fn print_snapshot() -> ExitCode {
    let readings = providers::snapshot();
    let failed = readings.iter().any(|r| r.error.is_some());
    let blocks: Vec<String> = readings
        .iter()
        .map(|r| model::reading_lines(r, None).join("\n"))
        .collect();
    println!("{}", blocks.join("\n\n"));
    if failed {
        ExitCode::from(1)
    } else {
        ExitCode::SUCCESS
    }
}

fn test_notifications() -> ExitCode {
    match storage::load_channels(&storage::channels_path()) {
        Ok(channels) => match notify::dispatch_notification(
            &channels,
            "Agent Quotas",
            "Test notification across enabled channels.",
        ) {
            Ok(()) => {
                println!("Test notification sent.");
                ExitCode::SUCCESS
            }
            Err(err) => {
                eprintln!("{}", err);
                ExitCode::from(1)
            }
        },
        Err(err) => {
            eprintln!("{}", err);
            ExitCode::from(1)
        }
    }
}

fn run_install_shortcut(desktop: bool) -> ExitCode {
    match shortcut::install_shortcut(desktop) {
        Ok(paths) => {
            for path in paths {
                println!("Installed shortcut: {}", path.display());
            }
            ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("{}", err);
            ExitCode::from(1)
        }
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let allow_multiple = args.iter().any(|a| a == "--allow-multiple");
    let desktop_shortcut = args.iter().any(|a| a == "--desktop");

    let needs_console = args.iter().any(|a| {
        matches!(
            a.as_str(),
            "--help"
                | "-h"
                | "--version"
                | "-V"
                | "--snapshot"
                | "--test-notify"
                | "--install-shortcut"
        )
    });
    if needs_console {
        attach_parent_console_if_needed();
    }

    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!("agent-quota-widget {}", env!("CARGO_PKG_VERSION"));
        println!(
            "Usage: agent-quota-widget [--snapshot | --gui | --tray | --test-notify | --install-shortcut [--desktop] | --version] [--allow-multiple]"
        );
        return ExitCode::SUCCESS;
    }
    if args.iter().any(|a| a == "--version" || a == "-V") {
        println!("agent-quota-widget {}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    if args.iter().any(|a| a == "--snapshot") {
        return print_snapshot();
    }
    if args.iter().any(|a| a == "--gui") {
        return gui::run_gui(allow_multiple);
    }
    if args.iter().any(|a| a == "--test-notify") {
        return test_notifications();
    }
    if args.iter().any(|a| a == "--install-shortcut") {
        return run_install_shortcut(desktop_shortcut);
    }
    if args.iter().any(|a| a == "--tray") {
        return tray::run_tray_daemon(allow_multiple, false);
    }

    tray::run_tray_daemon(allow_multiple, true)
}
