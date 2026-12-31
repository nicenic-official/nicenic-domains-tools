# A Linux lab for deleted Nginx logs and open file descriptors

Can a process that only reads a file keep 16 MiB of disk space in use after Nginx has switched to a new log? Run the same three HTTP requests with and without GNU `tail -f`, then compare the final two measurements.

**[nginx_log_lab.py](./nginx_log_lab.py)** starts a temporary Nginx master with two workers on a loopback port. Each case uses a new directory, its own PID file and a fixed, unbuffered access log. No system service or production log is used.

## Run the experiment

Use a regular user in a private, writable directory on a Linux test machine with at least 100 MiB free. The script requires Python 3.9 or newer, a standalone Nginx build with the HTTP proxy, FastCGI, uWSGI and SCGI modules, curl, GNU coreutils, procps, lsof and access to your own processes under `/proc`. The `-e` switch requires Nginx 1.19.5 or newer.

Place the script next to this README and open a terminal there. If `nginx` is on your path, this command runs all four cases.

```bash
python3 nginx_log_lab.py all
```

If your binary is elsewhere, supply its absolute path. The example below selects just the reader case.

```bash
NGINX_BIN=/usr/sbin/nginx python3 nginx_log_lab.py reader
```

The script refuses to run as root. It starts GNU tail itself in the reader case and stops that process when the measurement is complete. It removes its test files after each case, so save the terminal output if you want to compare runs.

## Follow one record through four cases

The fixture consists of synthetic log lines. A request for `/start-0001` brings the initial file to exactly 16,777,216 bytes. Every case then changes the pathname and requests `/during`. The entry `/during 200` adds 12 bytes including its newline.

The script checks the final bytes through an open file descriptor, asks its own Nginx master to reopen the logs, and waits until the original master and workers hold the new file. The request for `/after` must write exactly 11 bytes to the active path.

| Case | Before the reopen | What to look for afterward |
| --- | --- | --- |
| `unlink` | The name is gone and three Nginx descriptors still refer to the original file. | The old references disappear. |
| `reader` | GNU `tail -f` also holds the old file. | One matching reader remains until the script stops its own tail process. |
| `replace` | An empty file occupies the original path. | The replacement receives `/after` but never received `/during`. |
| `rotate` | The same inode is reachable as `access.log.1`. | The named archive retains `/during` and still consumes space. |

## Read the numbers

We ran the four cases three times using Nginx 1.30.9, GNU coreutils 9.7 and lsof 4.99.4 on ext4. Below are selected columns from the `reader` case. All sizes are bytes. The baseline for `df_used_delta` is the first row of this case.

```text
stage           path_bytes  old_ngx  reader  du_dir     df_used_delta
initial           16777216        3       0  16781312                0
name-changed             -        3       1      4096                0
during                   -        3       1      4096             4096
after-reopen            11        0       1      8192             8192
reader-closed           11        0       0      8192        -16773120
```

`old_ngx` counts Nginx descriptors for the original device and inode. `reader` counts descriptors held by the additional tail process. A dash in `path_bytes` means the original pathname is absent. A dash in `old_bytes` or `old_alloc` means the monitored processes have no remaining handle to inspect. The rotation case shows why the latter doesn't prove that the file was deleted.

The old log used 16,781,312 bytes of storage after the second request. Closing the reader released that allocation. The new 11-byte log used one 4,096-byte block. The script checks file identity, records and holder counts. Filesystem totals are measurements, since allocation rules and concurrent writes can change them.

## If a check fails

Check `nginx -V` for missing modules, make sure the working directory is writable, and confirm that `lsof` and `/proc` can see your own Nginx workers. If the loopback port was taken between selection and startup, rerun in a quiet test environment.

The two most useful references for interpreting a run are **[Linux unlink semantics](https://man7.org/linux/man-pages/man2/unlink.2.html)** and **[the Nginx log rotation procedure](https://nginx.org/en/docs/control.html#logs)**. Compare `reader` with `rotate` before drawing conclusions from an empty open-file list. Only one of those cases needs a running reader to keep the old bytes around.
