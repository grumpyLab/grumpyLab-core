# Make Recovery Bundles, and Start from Them

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Copies of the Git repositories for a rebuild without GitHub or the internet

What has to exist outside GitHub, and what the bundles hold, is in the [bootstrap order](../specifications/bootstrap-order-specification.md#recovery-copies). `<core>` and `<configuration>` are the two checkouts; the commands run in `<core>`.

## 1. Make the bundles

1. Fetch `main` of both clones ([how it gets its token](../specifications/access-specification.md#github-from-the-toolbox)):

   ```bash
   scripts/toolbox make github-fetch
   ```

2. If `recovery-bundles/` exists in the core from the last time, move it away: the folder has to be new or empty. Then write the bundles, and check them:

   ```bash
   scripts/toolbox make recovery-bundles
   scripts/toolbox make recovery-bundles-check
   ```

   The output and `MANIFEST` show each bundle's commit and its date. `WARNING` means that GitHub has a newer `main`: repeat step 1, and make the bundles again. The private configuration can't be compared without a login, so look at its date.

   They go into `<core>/recovery-bundles/`, which Git ignores. **Don't name a folder elsewhere:** the toolbox sees only the two checkouts, so the script refuses it.
3. Copy the folder to your offline media. **It holds the private configuration:** keep it like the configuration, and publish it nowhere.

## 2. Start from them instead of GitHub

`<folder>` is the copy from your offline media.

1. Clone the configuration and the core, at the commit that the configuration names:

   ```bash
   git clone <folder>/config.bundle <configuration>
   git clone <folder>/core.bundle <core>
   git -C <core> checkout "$(cat <configuration>/core.ref)"
   ```

2. Create the toolbox ([steps](./set-up-the-toolbox.md#create-the-toolbox)). Without the internet this works only with the image that is on the workstation already.
3. Put the certificates collection where the toolbox sees it, in the core's `recovery-bundles/`, which Git ignores. Git can't clone a bundle through a `file://` URL, so this is a bare clone:

   ```bash
   mkdir -p recovery-bundles
   git clone --bare <folder>/grumpyLab-ansible-cert_get_put.bundle recovery-bundles/collection.git
   ```

4. Beside it, write the file `recovery-bundles/requirements.yml`, with the path as the toolbox sees it:

   ```yaml
   collections:
     - name: file:///workspace/grumpyLab/recovery-bundles/collection.git
       type: git
       version: main
   ```

5. Install the collection from there:

   ```bash
   scripts/toolbox make certificates-collection CERTIFICATES_REQUIREMENTS=recovery-bundles/requirements.yml
   ```

6. **As long as GitHub can't be reached,** give the same setting to `certificates-get`, `certificates-put`, `certificates-bootstrap`, and `certificates-check` too, for example:

   ```bash
   scripts/toolbox make certificates-check CERTIFICATES_REQUIREMENTS=recovery-bundles/requirements.yml
   ```

   Each of them installs the collection again, and without the setting it asks GitHub.
7. Go on with [step 3 of the build](../specifications/bootstrap-order-specification.md#path-1-build-from-scratch).
