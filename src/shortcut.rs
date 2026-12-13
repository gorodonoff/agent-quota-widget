use crate::icon::build_ico_bytes;
use crate::storage::config_dir;
use std::fs;
use std::path::{Path, PathBuf};

#[allow(dead_code)]
const APP_BUNDLE_ID: &str = "io.github.gorodonoff.AgentQuotas";

#[allow(dead_code)]
pub fn ps_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "''"))
}

#[allow(dead_code)]
pub fn sh_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

#[allow(dead_code)]
pub fn ensure_ico_file(dir: &Path) -> Result<PathBuf, String> {
    fs::create_dir_all(dir)
        .map_err(|err| format!("Failed to create config directory {}: {}", dir.display(), err))?;
    let ico_path = dir.join("agent-quotas.ico");
    fs::write(&ico_path, build_ico_bytes())
        .map_err(|err| format!("Failed to write icon {}: {}", ico_path.display(), err))?;
    Ok(ico_path)
}

#[allow(dead_code)]
pub fn find_png_icon(exe_path: &Path) -> Option<PathBuf> {
    let exe_dir = exe_path.parent()?;
    let candidates = [
        exe_dir.join("assets").join("agent-quotas.png"),
        exe_dir
            .parent()
            .and_then(|p| p.parent())
            .map(|p| p.join("assets").join("agent-quotas.png"))
            .unwrap_or_default(),
    ];
    candidates.into_iter().find(|p| !p.as_os_str().is_empty() && p.is_file())
}

#[allow(dead_code)]
pub fn build_macos_plist() -> String {
    format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n\
         <!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n\
         <plist version=\"1.0\">\n\
         <dict>\n\
           <key>CFBundleName</key><string>Agent Quotas</string>\n\
           <key>CFBundleDisplayName</key><string>Agent Quotas</string>\n\
           <key>CFBundleIdentifier</key><string>{APP_BUNDLE_ID}</string>\n\
           <key>CFBundleVersion</key><string>1.0</string>\n\
           <key>CFBundlePackageType</key><string>APPL</string>\n\
           <key>CFBundleExecutable</key><string>AgentQuotas</string>\n\
           <key>CFBundleIconFile</key><string>agent-quotas.png</string>\n\
         </dict>\n\
         </plist>\n"
    )
}

#[allow(dead_code)]
pub fn build_linux_desktop_entry(exe_path: &Path, work_dir: &Path, icon_value: &str) -> String {
    format!(
        "[Desktop Entry]\n\
         Type=Application\n\
         Name=Agent Quotas\n\
         Comment=Cross-platform AI subscription quota dashboard\n\
         Exec={}\n\
         Path={}\n\
         Icon={}\n\
         Terminal=false\n\
         StartupWMClass=AgentQuotas\n\
         Categories=Utility;Development;\n",
        sh_quote(&exe_path.to_string_lossy()),
        work_dir.display(),
        icon_value,
    )
}

pub fn install_shortcut(desktop: bool) -> Result<Vec<PathBuf>, String> {
    let exe = std::env::current_exe()
        .map_err(|err| format!("Failed to resolve current executable: {}", err))?;
    let work_dir = exe
        .parent()
        .ok_or_else(|| "Executable has no parent directory.".to_string())?
        .to_path_buf();

    install_shortcut_for_exe(&exe, &work_dir, desktop)
}

#[cfg(windows)]
fn install_shortcut_for_exe(
    exe: &Path,
    work_dir: &Path,
    desktop: bool,
) -> Result<Vec<PathBuf>, String> {
    use std::os::windows::process::CommandExt;
    use std::process::Command;

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    let ico_path = ensure_ico_file(&config_dir())?;
    let appdata = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("USERPROFILE").map(PathBuf::from))
        .ok_or_else(|| "Neither APPDATA nor USERPROFILE is set.".to_string())?;
    let start_dir = appdata
        .join("Microsoft")
        .join("Windows")
        .join("Start Menu")
        .join("Programs");

    let mut targets = vec![start_dir.join("Agent Quotas.lnk")];
    if desktop {
        let home = std::env::var_os("USERPROFILE")
            .map(PathBuf::from)
            .ok_or_else(|| "USERPROFILE is not set.".to_string())?;
        targets.push(home.join("Desktop").join("Agent Quotas.lnk"));
    }

    let mut created = Vec::with_capacity(targets.len());
    for link_path in targets {
        if let Some(parent) = link_path.parent() {
            fs::create_dir_all(parent).map_err(|err| {
                format!("Failed to create shortcut folder {}: {}", parent.display(), err)
            })?;
        }
        let _ = fs::remove_file(&link_path);
        let script = [
            "$ws = New-Object -ComObject WScript.Shell".to_string(),
            format!("$sc = $ws.CreateShortcut({})", ps_quote(&link_path.to_string_lossy())),
            format!("$sc.TargetPath = {}", ps_quote(&exe.to_string_lossy())),
            "$sc.Arguments = ''".to_string(),
            format!("$sc.WorkingDirectory = {}", ps_quote(&work_dir.to_string_lossy())),
            "$sc.Description = 'Agent Quotas subscription dashboard'".to_string(),
            format!(
                "$sc.IconLocation = {}",
                ps_quote(&format!("{},0", ico_path.display()))
            ),
            "$sc.Save()".to_string(),
        ]
        .join("; ");

        let output = Command::new("powershell.exe")
            .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", &script])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .map_err(|err| format!("Failed to invoke powershell.exe: {}", err))?;
        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
            return Err(format!(
                "Shortcut creation failed ({}): {}",
                link_path.display(),
                stderr
            ));
        }
        created.push(link_path);
    }
    Ok(created)
}

#[cfg(target_os = "macos")]
fn install_shortcut_for_exe(
    exe: &Path,
    _work_dir: &Path,
    _desktop: bool,
) -> Result<Vec<PathBuf>, String> {
    use std::os::unix::fs::PermissionsExt;

    let home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .ok_or_else(|| "HOME is not set.".to_string())?;
    let bundle = home.join("Applications").join("Agent Quotas.app");
    let macos_dir = bundle.join("Contents").join("MacOS");
    let res_dir = bundle.join("Contents").join("Resources");
    fs::create_dir_all(&macos_dir)
        .map_err(|err| format!("Failed to create {}: {}", macos_dir.display(), err))?;
    fs::create_dir_all(&res_dir)
        .map_err(|err| format!("Failed to create {}: {}", res_dir.display(), err))?;

    let launcher = macos_dir.join("AgentQuotas");
    let script = format!("#!/usr/bin/env bash\nexec {} \"$@\"\n", sh_quote(&exe.to_string_lossy()));
    fs::write(&launcher, script)
        .map_err(|err| format!("Failed to write {}: {}", launcher.display(), err))?;
    let _ = fs::set_permissions(&launcher, fs::Permissions::from_mode(0o755));

    if let Some(png_path) = find_png_icon(exe) {
        let _ = fs::copy(png_path, res_dir.join("agent-quotas.png"));
    }

    let plist_path = bundle.join("Contents").join("Info.plist");
    fs::write(&plist_path, build_macos_plist())
        .map_err(|err| format!("Failed to write {}: {}", plist_path.display(), err))?;

    Ok(vec![bundle])
}

#[cfg(all(unix, not(target_os = "macos")))]
fn install_shortcut_for_exe(
    exe: &Path,
    work_dir: &Path,
    _desktop: bool,
) -> Result<Vec<PathBuf>, String> {
    use std::os::unix::fs::PermissionsExt;

    let data_dir = std::env::var_os("XDG_DATA_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local").join("share")))
        .ok_or_else(|| "Neither XDG_DATA_HOME nor HOME is set.".to_string())?;
    let apps_dir = data_dir.join("applications");
    fs::create_dir_all(&apps_dir)
        .map_err(|err| format!("Failed to create {}: {}", apps_dir.display(), err))?;

    let icon_value = find_png_icon(exe)
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_else(|| "utilities-system-monitor".to_string());

    let desktop_file = apps_dir.join("agent-quotas.desktop");
    fs::write(
        &desktop_file,
        build_linux_desktop_entry(exe, work_dir, &icon_value),
    )
    .map_err(|err| format!("Failed to write {}: {}", desktop_file.display(), err))?;
    let _ = fs::set_permissions(&desktop_file, fs::Permissions::from_mode(0o755));

    Ok(vec![desktop_file])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ps_quote_escapes_single_quotes() {
        assert_eq!(ps_quote("C:\\O'Brien\\App"), "'C:\\O''Brien\\App'");
    }

    #[test]
    fn sh_quote_escapes_single_quotes() {
        assert_eq!(sh_quote("/opt/O'Brien/bin"), "'/opt/O'\\''Brien/bin'");
    }

    #[test]
    fn macos_plist_and_linux_desktop_entry_contain_expected_fields() {
        let plist = build_macos_plist();
        assert!(plist.contains("<string>Agent Quotas</string>"));
        assert!(plist.contains(APP_BUNDLE_ID));
        assert!(plist.contains("<string>AgentQuotas</string>"));
        assert!(plist.contains("<string>agent-quotas.png</string>"));

        let entry = build_linux_desktop_entry(
            Path::new("/opt/agent quotas/agent-quota-widget"),
            Path::new("/opt/agent quotas"),
            "utilities-system-monitor",
        );
        assert!(entry.contains("[Desktop Entry]"));
        assert!(entry.contains("Exec='/opt/agent quotas/agent-quota-widget'"));
        assert!(entry.contains("Path=/opt/agent quotas"));
        assert!(entry.contains("Icon=utilities-system-monitor"));
        assert!(entry.contains("Terminal=false"));
        assert!(entry.contains("StartupWMClass=AgentQuotas"));
    }
}
