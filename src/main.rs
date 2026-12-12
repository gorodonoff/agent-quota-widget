mod model;
mod providers;
mod storage;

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

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().any(|a| a == "--snapshot") {
        return print_snapshot();
    }
    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!("agent-quota-widget (Rust Stage 1 CLI)");
        println!("Usage: agent-quota-widget [--snapshot]");
        return ExitCode::SUCCESS;
    }

    eprintln!(
        "Stage 1 Rust core active (config dir: {}). Running --snapshot (tray/GUI coming in Stages 2-3):",
        storage::config_dir().display()
    );
    print_snapshot()
}
