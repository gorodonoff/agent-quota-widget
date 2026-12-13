mod alerts;
mod gui;
mod icon;
mod instance;
mod model;
mod notify;
mod providers;
mod storage;
mod tray;

use std::process::ExitCode;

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

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let allow_multiple = args.iter().any(|a| a == "--allow-multiple");

    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!("agent-quota-widget (Rust)");
        println!(
            "Usage: agent-quota-widget [--snapshot | --gui | --tray | --test-notify] [--allow-multiple]"
        );
        return ExitCode::SUCCESS;
    }
    if args.iter().any(|a| a == "--snapshot") {
        return print_snapshot();
    }
    if args.iter().any(|a| a == "--gui") {
        return gui::run_gui();
    }
    if args.iter().any(|a| a == "--test-notify") {
        return test_notifications();
    }
    if args.iter().any(|a| a == "--tray") {
        return tray::run_tray_daemon(allow_multiple, false);
    }

    tray::run_tray_daemon(allow_multiple, true)
}
