# Make Recovery Bundles, and Start from Them

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-23  
**Status:** Active runbook  
**Scope:** Copies of the Git repositories for a rebuild without GitHub or the internet

What has to exist outside GitHub, and what the bundles hold, is in the [bootstrap order](../bootstrap-order.md#recovery-copies).

## 1. Make the bundles

1. On the host, fetch `main` of both clones. The toolbox has no GitHub login.

   ```bash
   git -C <core> fetch origin main
   git -C <configuration> fetch origin main
   ```

2. Write the bundles into a new or empty folder, and check them:

   ```bash
   scripts/toolbox make recovery-bundles BUNDLE_DIR=<folder>
   scripts/toolbox make recovery-bundles-check BUNDLE_DIR=<folder>
   ```

   Without `BUNDLE_DIR` they go into `recovery-bundles/` in the core, which Git ignores.
3. Copy the folder to your offline media. **It holds the private configuration:** keep it like the configuration, and publish it nowhere.

## 2. Start from them instead of GitHub

1. Clone the configuration and the core, at the commit that the configuration names:

   ```bash
   git clone <folder>/config.bundle <configuration>
   git clone <folder>/core.bundle <core>
   git -C <core> checkout "$(cat <configuration>/core.ref)"
   ```

2. Unpack the certificates collection into a folder that Git ignores inside the core's checkout, such as `recovery-bundles/`, so that the toolbox sees it. Git can't clone a bundle through a `file://` URL, so this is a bare clone:

   ```bash
   git clone --bare <folder>/grumpyLab-ansible-cert_get_put.bundle <collection>.git
   ```

3. Beside it, write a requirements file that names `git+file://<collection>.git` at version `main`, with its path as the toolbox sees it. Install from that:

   ```bash
   make -C <core> CERTIFICATES_REQUIREMENTS=<file> certificates-collection
   ```

4. Go on with [step 3 of the build](../bootstrap-order.md#path-1-build-from-scratch).
