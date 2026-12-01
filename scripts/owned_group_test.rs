    #[cfg(unix)]
    #[test]
    fn reaped_chrome_process_cannot_signal_a_reused_group_id() {
        use std::os::unix::process::CommandExt;
        let mut unrelated = Command::new("/bin/sleep")
            .arg("30")
            .process_group(0)
            .spawn()
            .unwrap();
        let mut child = Command::new("/usr/bin/true").spawn().unwrap();
        child.wait().unwrap();
        let process = ChromeProcess {
            child,
            // Model a stale numeric group ID now identifying another session.
            pgid: Some(unrelated.id() as i32),
            ws_url: String::new(),
            temp_user_data_dir: None,
            temp_nss_home: None,
            #[cfg(target_os = "linux")]
            xvfb: None,
        };
        drop(process);
        // Wait for an erroneously delivered SIGKILL to become observable.
        std::thread::sleep(Duration::from_millis(100));
        let status = unrelated.try_wait().unwrap();
        if status.is_none() {
            unrelated.kill().unwrap();
            unrelated.wait().unwrap();
        }
        assert!(status.is_none(), "cleanup signaled an unrelated process group");
    }
