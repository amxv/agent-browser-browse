    /// Starts an unrelated process group and a reaped child, then hands the
    /// cleanup a handle whose stale group ID now names the unrelated group.
    /// Fails when the cleanup signals that group.
    #[cfg(unix)]
    fn assert_reaped_handle_spares_unrelated_group(cleanup: impl FnOnce(ChromeProcess)) {
        use std::os::unix::process::CommandExt;
        let mut unrelated = Command::new("/bin/sleep")
            .arg("30")
            .process_group(0)
            .spawn()
            .unwrap();
        let mut child = Command::new("/usr/bin/true").spawn().unwrap();
        child.wait().unwrap();
        cleanup(ChromeProcess::for_test_in_group(child, Some(unrelated.id() as i32)));
        // Wait for an erroneously delivered SIGKILL to become observable.
        std::thread::sleep(Duration::from_millis(100));
        let status = unrelated.try_wait().unwrap();
        if status.is_none() {
            unrelated.kill().unwrap();
            unrelated.wait().unwrap();
        }
        assert!(status.is_none(), "cleanup signaled an unrelated process group");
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
