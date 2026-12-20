//! Browse-build behavior for agent-browser-browse.
//!
//! `scripts/patch_upstream.py` copies this file into an upstream tag as
//! `cli/src/native/browse.rs` and calls it from small hooks in upstream code.
//! Logic belongs here, where it is compiled and tested as one module; the
//! upstream edits stay one-line calls.

use std::path::{Path, PathBuf};
#[cfg(target_os = "linux")]
use std::time::Duration;

use serde_json::{json, Value};

use super::browser::BrowserManager;
use super::cdp::chrome::LaunchOptions;
use super::cdp::client::CdpClient;
use super::cdp::types::RemoteObject;

#[cfg(target_os = "macos")]
const MACOS_CHROME: &str = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

// ---------------------------------------------------------------------------
// Chrome discovery
// ---------------------------------------------------------------------------

/// Installed stable Chrome, preferred over cached Chrome for Testing. No user
/// profile is selected without an explicit request.
#[cfg(target_os = "macos")]
pub(crate) fn default_chrome() -> Option<PathBuf> {
    let path = PathBuf::from(MACOS_CHROME);
    path.is_file().then_some(path)
}

#[cfg(target_os = "linux")]
pub(crate) fn default_chrome() -> Option<PathBuf> {
    use std::os::unix::fs::PermissionsExt;
    let mut candidates = Vec::new();
    for directory in std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default()) {
        for name in ["google-chrome-stable", "google-chrome"] {
            candidates.push(directory.join(name));
        }
    }
    for name in [
        "/opt/google/chrome/chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/google-chrome",
    ] {
        candidates.push(PathBuf::from(name));
    }
    candidates.into_iter().find(|path| {
        path.metadata()
            .is_ok_and(|meta| meta.is_file() && meta.permissions().mode() & 0o111 != 0)
    })
}

#[cfg(not(any(target_os = "macos", target_os = "linux")))]
pub(crate) fn default_chrome() -> Option<PathBuf> {
    None
}

// ---------------------------------------------------------------------------
// Launch defaults
// ---------------------------------------------------------------------------

/// The options Chrome is actually launched with. Every launch path (including
/// new tabs) keeps a stable browser fingerprint; explicit caller arguments and
/// user agents still win.
pub(crate) fn launch_options(options: &LaunchOptions, chrome_path: &Path) -> LaunchOptions {
    let mut browse = options.clone();
    if browse.effectively_headless()
        && !browse
            .args
            .iter()
            .any(|arg| arg == "--screen-info" || arg.starts_with("--screen-info="))
    {
        browse
            .args
            .push("--screen-info={1920x1080 devicePixelRatio=1}".to_string());
    }
    if let Some(arg) = browse
        .args
        .iter_mut()
        .rev()
        .find(|arg| arg.starts_with("--disable-blink-features="))
    {
        if !arg
            .trim_start_matches("--disable-blink-features=")
            .split(',')
            .any(|feature| feature == "AutomationControlled")
        {
            if !arg.ends_with('=') {
                arg.push(',');
            }
            arg.push_str("AutomationControlled");
        }
    } else {
        browse
            .args
            .push("--disable-blink-features=AutomationControlled".to_string());
    }
    let mut launch_user_agent = None;
    if browse.effectively_headless()
        && browse.user_agent.is_none()
        && !browse
            .args
            .iter()
            .any(|arg| arg.starts_with("--user-agent="))
    {
        if let Some(user_agent) = headless_user_agent(chrome_path) {
            browse.args.push(format!("--user-agent={user_agent}"));
            launch_user_agent = Some(user_agent);
        }
    }
    set_launch_user_agent(launch_user_agent);
    browse
}

#[cfg(target_os = "macos")]
fn headless_user_agent(chrome_path: &Path) -> Option<String> {
    if chrome_path != Path::new(MACOS_CHROME) {
        return None;
    }
    let output = std::process::Command::new("/usr/libexec/PlistBuddy")
        .args([
            "-c",
            "Print CFBundleShortVersionString",
            "/Applications/Google Chrome.app/Contents/Info.plist",
        ])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let version = String::from_utf8(output.stdout).ok()?;
    let major = version.trim().split('.').next()?;
    if major.parse::<u32>().ok()? < 100 {
        return None;
    }
    Some(format!("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"))
}

// A launch has a deadline, so the version probe gets a bound of its own: an
// executable that hangs on --version yields no user agent instead of a stall.
#[cfg(target_os = "linux")]
const VERSION_PROBE_TIMEOUT: Duration = Duration::from_secs(5);

#[cfg(target_os = "linux")]
fn headless_user_agent(chrome_path: &Path) -> Option<String> {
    use std::io::Read as _;
    // Only this architecture is packaged and verified by the fork.
    if !cfg!(target_arch = "x86_64") {
        return None;
    }
    let deadline = std::time::Instant::now() + VERSION_PROBE_TIMEOUT;
    let mut child = std::process::Command::new(chrome_path)
        .arg("--version")
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .spawn()
        .ok()?;
    let mut stdout = child.stdout.take()?;
    let (sender, receiver) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut text = String::new();
        let _ = stdout.read_to_string(&mut text);
        let _ = sender.send(text);
    });
    let text = receiver
        .recv_timeout(deadline.saturating_duration_since(std::time::Instant::now()))
        .ok();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break Some(status),
            Ok(None) if std::time::Instant::now() < deadline => {
                std::thread::sleep(Duration::from_millis(10))
            }
            _ => break None,
        }
    };
    let Some(status) = status else {
        let _ = child.kill();
        let _ = child.wait();
        return None;
    };
    if !status.success() {
        return None;
    }
    let major = google_chrome_major(&text?)?;
    Some(format!("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"))
}

#[cfg(not(any(target_os = "macos", target_os = "linux")))]
fn headless_user_agent(_chrome_path: &Path) -> Option<String> {
    None
}

/// The major version of a real `Google Chrome X.Y.Z.W` version string.
/// Rejects Chromium, Chrome for Testing, and unrelated numeric output.
#[cfg(any(target_os = "linux", test))]
fn google_chrome_major(output: &str) -> Option<u32> {
    let version = output
        .trim()
        .strip_prefix("Google Chrome ")?
        .split_whitespace()
        .next()?;
    let parts: Vec<u32> = version
        .split('.')
        .map(str::parse)
        .collect::<Result<_, _>>()
        .ok()?;
    if parts.len() != 4 || parts[0] < 100 {
        return None;
    }
    Some(parts[0])
}

// ---------------------------------------------------------------------------
// Client hints
// ---------------------------------------------------------------------------

// Chrome blanks high-entropy client hints (full version list, platform
// version, architecture) whenever --user-agent is set. The browse build sets
// that switch in headless mode, so it restores Chrome's own values per target
// with Emulation.setUserAgentOverride. Dedicated workers inherit the override.
static LAUNCH_USER_AGENT: std::sync::Mutex<Option<(String, Option<Value>)>> =
    std::sync::Mutex::new(None);

fn set_launch_user_agent(user_agent: Option<String>) {
    if let Ok(mut slot) = LAUNCH_USER_AGENT.lock() {
        *slot = user_agent.map(|user_agent| (user_agent, None));
    }
}

/// Restores the client hints the injected user agent blanked, on one target
/// before it resumes. Does nothing for an explicit or upstream user agent.
pub(crate) async fn restore_client_hints(client: &CdpClient, session_id: Option<&str>) {
    if let Some(params) = user_agent_override(client).await {
        let _ = client
            .send_command("Emulation.setUserAgentOverride", Some(params), session_id)
            .await;
    }
}

/// Override parameters for the browse-injected user agent, or None when the
/// launch used an explicit or upstream user agent. The connected browser must
/// report exactly the injected user agent, so a stale launch record never
/// applies to an external or later-connected browser. The full version comes
/// from the running browser, not the possibly newer installed bundle.
async fn user_agent_override(client: &CdpClient) -> Option<Value> {
    let user_agent = LAUNCH_USER_AGENT.lock().ok()?.as_ref()?.0.clone();
    let version = client
        .send_command_no_params("Browser.getVersion", None)
        .await
        .ok()?;
    if version.get("userAgent")?.as_str()? != user_agent {
        return None;
    }
    let full_version = version
        .get("product")?
        .as_str()?
        .rsplit('/')
        .next()?
        .to_string();
    if let Some((_, Some(params))) = LAUNCH_USER_AGENT.lock().ok()?.as_ref() {
        if params["userAgentMetadata"]["fullVersion"] == full_version.as_str() {
            return Some(params.clone());
        }
    }
    let params = user_agent_metadata(&user_agent, &full_version, platform_hints()?)?;
    if let Ok(mut slot) = LAUNCH_USER_AGENT.lock() {
        if let Some((current, cached)) = slot.as_mut() {
            if *current == user_agent {
                *cached = Some(params.clone());
            }
        }
    }
    Some(params)
}

/// Chrome's seeded GREASE brand list (components/embedder_support/user_agent_utils.cc).
fn brand_list(major: u32, version: &str, grease_suffix: &str) -> Vec<Value> {
    const CHARS: [&str; 11] = [" ", "(", ":", "-", ".", "/", ")", ";", "=", "?", "_"];
    const VERSIONS: [&str; 3] = ["8", "99", "24"];
    const ORDERS: [[usize; 3]; 6] = [
        [0, 1, 2],
        [0, 2, 1],
        [1, 0, 2],
        [1, 2, 0],
        [2, 0, 1],
        [2, 1, 0],
    ];
    let seed = major as usize;
    let grease = format!(
        "Not{}A{}Brand",
        CHARS[seed % CHARS.len()],
        CHARS[(seed + 1) % CHARS.len()]
    );
    let base = [
        (
            grease,
            format!("{}{grease_suffix}", VERSIONS[seed % VERSIONS.len()]),
        ),
        ("Chromium".to_string(), version.to_string()),
        ("Google Chrome".to_string(), version.to_string()),
    ];
    let mut shuffled = vec![Value::Null; base.len()];
    for (index, (brand, version)) in base.into_iter().enumerate() {
        shuffled[ORDERS[seed % ORDERS.len()][index]] = json!({"brand": brand, "version": version});
    }
    shuffled
}

fn user_agent_metadata(
    user_agent: &str,
    full_version: &str,
    (platform, platform_version): (&str, String),
) -> Option<Value> {
    let parts: Vec<u32> = full_version
        .split('.')
        .map(str::parse)
        .collect::<Result<_, _>>()
        .ok()?;
    if parts.len() != 4
        || parts[0] < 100
        || !user_agent.contains(&format!("Chrome/{}.0.0.0 ", parts[0]))
    {
        return None;
    }
    let architecture = if cfg!(target_arch = "aarch64") {
        "arm"
    } else if cfg!(target_arch = "x86_64") {
        "x86"
    } else {
        return None;
    };
    Some(json!({
        "userAgent": user_agent,
        "userAgentMetadata": {
            "brands": brand_list(parts[0], &parts[0].to_string(), ""),
            "fullVersionList": brand_list(parts[0], full_version, ".0.0.0"),
            "fullVersion": full_version,
            "platform": platform,
            "platformVersion": platform_version,
            "architecture": architecture,
            "model": "",
            "mobile": false,
            "bitness": "64",
            "wow64": false,
            "formFactors": ["Desktop"],
        }
    }))
}

#[cfg(target_os = "macos")]
fn platform_hints() -> Option<(&'static str, String)> {
    let output = std::process::Command::new("/usr/bin/sw_vers")
        .arg("-productVersion")
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let mut parts: Vec<u32> = String::from_utf8(output.stdout)
        .ok()?
        .trim()
        .split('.')
        .map(str::parse)
        .collect::<Result<_, _>>()
        .ok()?;
    if parts.is_empty() || parts.len() > 3 {
        return None;
    }
    parts.resize(3, 0);
    Some(("macOS", format!("{}.{}.{}", parts[0], parts[1], parts[2])))
}

// Chrome reports an empty platform version on Linux.
#[cfg(target_os = "linux")]
fn platform_hints() -> Option<(&'static str, String)> {
    Some(("Linux", String::new()))
}

#[cfg(not(any(target_os = "macos", target_os = "linux")))]
fn platform_hints() -> Option<(&'static str, String)> {
    None
}

// ---------------------------------------------------------------------------
// Isolated eval
// ---------------------------------------------------------------------------

/// Splits a leading `--main-world` flag off the `eval` arguments.
pub(crate) fn take_main_world_flag<'a>(rest: &[&'a str]) -> (bool, Vec<&'a str>) {
    let main_world = rest.first() == Some(&"--main-world");
    (main_world, rest[usize::from(main_world)..].to_vec())
}

/// Whether `eval` runs in a fresh isolated world: Chrome only, unless the
/// caller asked for the page's own world with `--main-world`.
pub(crate) fn wants_isolated_eval(cmd: &Value, engine: &str) -> bool {
    !cmd.get("mainWorld")
        .and_then(Value::as_bool)
        .unwrap_or(false)
        && super::actions::engine_has_chrome_extensions(engine)
}

/// Evaluates in a fresh isolated world on the active tab's main frame. The
/// world shares the DOM but not page globals or instrumented page functions.
pub(crate) async fn isolated_evaluate(
    mgr: &BrowserManager,
    script: &str,
) -> Result<RemoteObject, String> {
    let session_id = mgr.active_session_id()?.to_string();
    let tree = mgr
        .client
        .send_command_no_params("Page.getFrameTree", Some(&session_id))
        .await?;
    let frame_id = tree
        .pointer("/frameTree/frame/id")
        .and_then(Value::as_str)
        .ok_or("Could not resolve the main frame for evaluation")?
        .to_string();
    isolated_evaluate_in_frame(mgr, &session_id, &frame_id, script).await
}

/// Evaluates in a fresh isolated world on `frame_id`.
pub(crate) async fn isolated_evaluate_in_frame(
    mgr: &BrowserManager,
    session_id: &str,
    frame_id: &str,
    script: &str,
) -> Result<RemoteObject, String> {
    let context =
        super::element::create_frame_isolated_world(&mgr.client, session_id, frame_id).await?;
    mgr.eval_remote_object_in_context(session_id, script, context)
        .await
}

// ---------------------------------------------------------------------------
// Owned launcher
// ---------------------------------------------------------------------------

/// The command that spawns Chrome. With `AGENT_BROWSER_OWNED_LAUNCHER` (an
/// absolute executable) the caller's guardian starts Chrome as
/// `<launcher> --private-slingring-launch-proxy <chrome> <args>`.
#[cfg(not(windows))]
pub(crate) fn chrome_command(chrome_path: &Path) -> Result<std::process::Command, String> {
    let Some(launcher) = std::env::var_os("AGENT_BROWSER_OWNED_LAUNCHER") else {
        return Ok(std::process::Command::new(chrome_path));
    };
    if !Path::new(&launcher).is_absolute() {
        return Err("owned launcher requires an absolute executable".into());
    }
    let mut command = std::process::Command::new(launcher);
    command
        .arg("--private-slingring-launch-proxy")
        .arg(chrome_path);
    Ok(command)
}

/// `agent-browser --owned-launch-protocol` prints the launcher protocol this
/// build speaks, so a guardian can check it before setting the variable.
pub(crate) fn owned_launch_protocol_probe() -> bool {
    if std::env::args_os()
        .skip(1)
        .eq([std::ffi::OsString::from("--owned-launch-protocol")])
    {
        println!("owned-launch-v1");
        return true;
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn brand_list_matches_chrome() {
        let names = |list: Vec<Value>| -> Vec<String> {
            list.iter()
                .map(|b| {
                    format!(
                        "{}/{}",
                        b["brand"].as_str().unwrap(),
                        b["version"].as_str().unwrap()
                    )
                })
                .collect()
        };
        assert_eq!(
            names(brand_list(157, "157", "")),
            ["Not-A.Brand/99", "Google Chrome/157", "Chromium/157"]
        );
        assert_eq!(
            names(brand_list(158, "158.0.8127.37", ".0.0.0")),
            [
                "Chromium/158.0.8127.37",
                "Not.A/Brand/24.0.0.0",
                "Google Chrome/158.0.8127.37"
            ]
        );
    }

    #[test]
    fn user_agent_metadata_requires_matching_major() {
        let ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36";
        let hints = || ("Linux", String::new());
        let params = user_agent_metadata(ua, "158.0.8127.37", hints());
        if cfg!(any(target_arch = "aarch64", target_arch = "x86_64")) {
            let params = params.unwrap();
            assert_eq!(params["userAgent"], ua);
            assert_eq!(params["userAgentMetadata"]["fullVersion"], "158.0.8127.37");
            assert_eq!(
                params["userAgentMetadata"]["fullVersionList"]
                    .as_array()
                    .unwrap()
                    .len(),
                3
            );
        }
        assert!(user_agent_metadata(ua, "157.0.8103.52", hints()).is_none());
        assert!(user_agent_metadata(ua, "158.0.8127", hints()).is_none());
    }

    #[test]
    fn google_chrome_version_validation() {
        assert_eq!(
            google_chrome_major("Google Chrome 157.0.8103.39 "),
            Some(157)
        );
        assert_eq!(
            google_chrome_major("Google Chrome 152.0.7977.64"),
            Some(152)
        );
        for value in [
            "Chromium 157.0.8103.39",
            "Google Chrome for Testing 157.0.8103.39",
            "Google Chrome 157",
            "noise 157.0.8103.39",
            "Google Chrome 99.0.0.0",
        ] {
            assert_eq!(google_chrome_major(value), None, "{value}");
        }
    }

    #[test]
    fn launch_options_add_defaults_and_keep_explicit_choices() {
        let missing = Path::new("/nonexistent/browse-test-chrome");
        let options = LaunchOptions {
            args: vec!["--disable-blink-features=Foo".to_string()],
            ..Default::default()
        };
        let browse = launch_options(&options, missing);
        assert!(browse
            .args
            .contains(&"--disable-blink-features=Foo,AutomationControlled".to_string()));
        if options.effectively_headless() {
            assert!(browse
                .args
                .contains(&"--screen-info={1920x1080 devicePixelRatio=1}".to_string()));
        }
        assert!(!browse
            .args
            .iter()
            .any(|arg| arg.starts_with("--user-agent=")));

        let explicit = LaunchOptions {
            args: vec![
                "--screen-info={800x600}".to_string(),
                "--disable-blink-features=AutomationControlled".to_string(),
            ],
            ..Default::default()
        };
        assert_eq!(launch_options(&explicit, missing).args, explicit.args);
    }

    #[test]
    fn main_world_flag_must_come_first() {
        assert_eq!(
            take_main_world_flag(&["--main-world", "-b", "eA=="]),
            (true, vec!["-b", "eA=="])
        );
        assert_eq!(
            take_main_world_flag(&["1 + 1", "--main-world"]),
            (false, vec!["1 + 1", "--main-world"])
        );
        assert_eq!(take_main_world_flag(&[]), (false, vec![]));
    }

    #[test]
    fn isolated_eval_is_chrome_only_and_respects_main_world() {
        assert!(wants_isolated_eval(&json!({}), "chrome"));
        assert!(!wants_isolated_eval(&json!({"mainWorld": true}), "chrome"));
        assert!(!wants_isolated_eval(&json!({}), "lightpanda"));
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn version_probe_is_bounded() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let script = |name: &str, body: &str| {
            let path = dir.path().join(name);
            std::fs::write(&path, format!("#!/bin/sh\n{body}\n")).unwrap();
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700)).unwrap();
            path
        };
        let quick = script("quick", "echo 'Google Chrome 158.0.8127.37'");
        let hung = script("hung", "echo 'Google Chrome 158.0.8127.37'; exec sleep 60");
        if cfg!(target_arch = "x86_64") {
            let ua = headless_user_agent(&quick).unwrap();
            assert!(ua.contains("Chrome/158.0.0.0 "), "{ua}");
        }
        let start = std::time::Instant::now();
        assert_eq!(headless_user_agent(&hung), None);
        assert!(start.elapsed() < VERSION_PROBE_TIMEOUT + Duration::from_secs(2));
    }

    /// Starts an unrelated process group and a reaped child, then hands the
    /// cleanup a handle whose stale group ID now names the unrelated group.
    /// Fails when the cleanup signals that group.
    #[cfg(unix)]
    fn assert_reaped_handle_spares_unrelated_group(
        cleanup: impl FnOnce(super::super::cdp::chrome::ChromeProcess),
    ) {
        use std::os::unix::process::CommandExt;
        use std::process::Command;
        let mut unrelated = Command::new("/bin/sleep")
            .arg("30")
            .process_group(0)
            .spawn()
            .unwrap();
        let mut child = Command::new("/usr/bin/true").spawn().unwrap();
        child.wait().unwrap();
        cleanup(super::super::cdp::chrome::ChromeProcess::for_test_in_group(
            child,
            Some(unrelated.id() as i32),
        ));
        // Wait for an erroneously delivered SIGKILL to become observable.
        std::thread::sleep(Duration::from_millis(100));
        let status = unrelated.try_wait().unwrap();
        if status.is_none() {
            unrelated.kill().unwrap();
            unrelated.wait().unwrap();
        }
        assert!(
            status.is_none(),
            "cleanup signaled an unrelated process group"
        );
    }

    #[cfg(unix)]
    #[test]
    fn reaped_chrome_process_cannot_signal_a_reused_group_id() {
        assert_reaped_handle_spares_unrelated_group(drop);
    }

    #[cfg(unix)]
    #[test]
    fn reaped_chrome_process_kill_and_wait_cannot_signal_a_reused_group_id() {
        assert_reaped_handle_spares_unrelated_group(|mut process| {
            // The live unrelated group cannot be confirmed gone; that is an error,
            // never a signal.
            assert!(process.kill_and_wait().is_err());
        });
    }
}
