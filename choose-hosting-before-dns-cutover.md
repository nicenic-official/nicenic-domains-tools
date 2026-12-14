# Choose a hosting target and test it before a DNS cutover

Use this checklist when a domain already serves a working website and you need to choose between shared hosting, a VPS, a cloud server and a dedicated server. The first decision is what the application needs to run. The second is how to verify the new origin while the public hostname still points to the existing site.

## Match the target to the application

- **Shared hosting** provides a site account on a provider-managed stack. Check runtime versions, extensions, database quotas, job limits and how to attach the hostname.
- **A VPS** provides an isolated virtual environment. Choose a plan with administrative access if you need to install packages or operate a persistent worker. Assign ownership of patches, monitoring and backups.
- **A cloud server** can also be a virtual machine. Check how it is provisioned, how resizing affects the IP address and where persistent data lives when an instance is replaced. A single instance still needs a recovery plan.
- **A dedicated server** reserves the physical machine for one customer. It can suit sustained workloads or a single-tenant hardware requirement. Include the time to restore data on replacement hardware.

## Verify a candidate HTTPS origin

Configure the hostname and a valid certificate on the new origin first. Put a small file containing a unique release marker at a known path. If the new host accepts direct HTTPS connections, substitute your hostname, candidate IPv4 address and marker path in the example below. The example address is reserved for documentation.

```sh
curl --noproxy '*' --resolve www.example.com:443:192.0.2.10 \
  --silent --show-error --fail \
  https://www.example.com/release.txt
```

This test connects to the supplied address while keeping the URL hostname for HTTP routing, TLS server name indication and certificate verification. It applies to this curl invocation. Public DNS stays as configured.

Compare the returned text with the marker you deployed. A redirect or a generic success page is insufficient evidence. If an origin only accepts traffic from a CDN, use the host’s authorized preview route. Test the normal public URL through the CDN separately.

## Cutover criteria

Check an application route and a read from the intended database, then verify how writes will stay consistent during the transition. Keep the previous origin available until you have checked the public hostname and have a workable rollback path.

For planning, use **[NiceNIC VPS configurations](https://nicenic.com/hosting/vps.php)** to compare OS and memory, **[cloud server options](https://nicenic.com/hosting/cloud.php)** for regional instances, and **[dedicated server specifications](https://nicenic.com/hosting/dedicated-servers.php)** for physical hardware. The curl reference documents how **[--resolve](https://curl.se/docs/manpage.html#--resolve)** scopes a mapping to a host and port.
