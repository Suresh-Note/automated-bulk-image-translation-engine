# Deploy Image Translate on Oracle Always Free

In the OCI home region, create an Always Free–eligible Ubuntu 24.04 ARM VM using `VM.Standard.A1.Flex`. Budget **2 OCPUs, 12 GB RAM and a 50 GB boot volume** across your existing free allowance. Check the eligibility label and estimate before creating the VM. If free capacity is unavailable, wait. [Oracle Always Free limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

Assign a public IP and point a DNS hostname you control to it. Allow incoming TCP 80 and 443 in the OCI network rules and the Ubuntu firewall, plus SSH for administrators and the deployment connection. Keep application and browser debugging ports private. Automatic HTTPS requires working public DNS and certificate issuance.

Install Git, curl, Docker Engine and the Docker Compose plugin on the VM. The deployment SSH user must be able to run Docker. [Ubuntu Docker installation](https://docs.docker.com/engine/install/ubuntu/)

On the VM, run `install -d -m 700 ~/image-translate` and create `~/image-translate/.env` with permissions 600. Set:

    APP_DOMAIN=translate.example.com
    SUPABASE_URL=https://YOUR_PROJECT.supabase.co
    SUPABASE_PUBLISHABLE_KEY=YOUR_PUBLISHABLE_KEY
    AUTH_ADMIN_USER_ID=YOUR_ADMIN_USER_UUID

Use your existing Supabase project's values. Add any required workspace auth settings to the same file. Set the Supabase Site URL to the public HTTPS origin and allow its exact `/api/auth/callback` URL.

In GitHub repository settings, configure the **production** environment with variables `ORACLE_HOST` and `ORACLE_USER` and secrets `ORACLE_SSH_KEY` and `ORACLE_KNOWN_HOSTS`. Use a dedicated deployment key whose public half is authorized on the VM. From the trusted VM console, read `/etc/ssh/ssh_host_ed25519_key.pub`; the known-hosts entry consists of the exact ORACLE_HOST, one space, then the public key type and base64 value.

Set the **repository** Actions variable `ORACLE_DEPLOY_ENABLED=true` after setup. Run **Image Translate CI** manually on main or push to main. Both CI jobs must pass before the deployment job copies the tested commit and builds it on the VM. Application data and TLS state use persistent Docker volumes. The public website uses FastAPI's worker; n8n is optional.

For acceptance, sign in, translate a known image, inspect the text and download the PNG. After restarting the VM, sign in again and download that result from history. Back up the translation volume separately before production use.
