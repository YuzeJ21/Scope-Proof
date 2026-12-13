# ScopeProof owner pilot

Use this kit on the selected Mac for the constructed Build B review. It contains
the candidate installer, the original fixture and the setup and recovery tools.
It contains no owner configuration, credentials or private keys. Keep earlier
kits with their matching recovery materials.

## Check the files

Extract the ZIP, open Terminal in the extracted folder and run the checks
below. Compare the installer digest in the inventory with the one supplied
separately. Stop if any checksum differs.

    cd -P .
    shasum -a 256 -c SHA256SUMS.txt
    PILOT_PYTHON=python3
    "$PILOT_PYTHON" --version

Use Python 3.11 or newer. If the system Python is older, set
`PILOT_PYTHON=python3.12` or use the full path to an installed compatible
interpreter. The first installation requires access to the pilot dependencies.

For a new installation, follow [owner setup and browser checks](OWNER_BROWSER_LIFECYCLE.md).
For an existing recovery set, skip setup and go to [verify a received copy](#verify-a-received-copy).

## Prepare a local recovery set

Stop the pilot. Run this from the extracted kit after the guided browser
exercise. Use the correct pilot root and an unused folder name. Supply
filenames under `config` and `exports`, keeping secrets out of command lines.

    PILOT_ROOT="$HOME/ScopeProofPilot"
    "$PILOT_ROOT/runtime/bin/python" -m scripts.prepare_owner_recovery \
      --root "$PILOT_ROOT" --config owner-rotated.json \
      --report browser-rotated-comparison.html --name build-b-001

For an offline rehearsal before rotation, use `owner.json` and
`setup-comparison.html`. This only checks the recovery workflow. Browser
trust, access and rotation still require their own observations.

Save the **printed inventory SHA-256 separately**. The new folder under
`$PILOT_ROOT/backups` contains the archive, receipt, comparison, 14 original
inputs and checksum inventory. This command is specific to the original
Build B record. It refuses other reviews or changed files and preserves
existing sets. The result is local plaintext. It does not encrypt or transfer
files. Keep credentials, keys and the matching installer separate. Only use
an owner-approved encrypted destination for an off-host copy.

## Verify a received copy

Use the kit matching the retained installer. Open a new Terminal in the kit
folder. With the pilot stopped, set up a fresh Python 3.11+ environment using
an approved source of dependencies. Choose a new environment name if needed.

    cd -P .
    shasum -a 256 -c SHA256SUMS.txt
    PILOT_PYTHON=python3
    "$PILOT_PYTHON" --version

If required, set `PILOT_PYTHON` to a compatible interpreter before continuing.

    "$PILOT_PYTHON" -m venv recovery-env
    . recovery-env/bin/activate
    python -m pip install './artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl[pilot]'
    python -m pip check

Use canonical, absolute paths with no symbolic links. Replace both placeholders
below. Use the digest recorded at preparation time, independently of this copy.

    RECEIVED=/absolute/path/to/received-set
    INVENTORY=INDEPENDENTLY_RETAINED_SHA256
    python -m scripts.verify_owner_recovery "$RECEIVED" \
      --inventory-sha256 "$INVENTORY" \
      --wheel "$PWD/artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl" \
      --packet "$PWD/artifacts/constructed-ci-walkthrough.zip"

Proceed only if all 17 payloads verify. New inventories bind the retained
installer's exact digest. Earlier hand-assembled inventories can establish
report compatibility only. Several installers produce identical reports.

## Restore separately and compare

Use new output paths outside the pilot and the received set. Stop on any
failure. The commands below use the installed tools in the activated environment.

    umask 077
    NEW_STORE="$HOME/ScopeProof-restored-001"
    NEW_REPORT="$HOME/ScopeProof-restored-001.html"
    REVIEW=c643e15d-4fce-45f6-975d-eff780a093d9
    INPUTS="$RECEIVED/inputs/inputs"
    scopeproof-pilot restore --backup "$RECEIVED/archive/reviews.json" \
      --destination "$NEW_STORE" &&
    cmp "$NEW_STORE/$REVIEW.json" "$INPUTS/B-review.json" &&
    scopeproof ci-snapshot "$REVIEW" "$INPUTS/B-targeted-scopeproof-manifest.json" \
      --previous-manifest "$INPUTS/B-scopeproof-manifest.json" \
      --storage-dir "$NEW_STORE" --output "$NEW_REPORT" &&
    cmp "$NEW_REPORT" "$RECEIVED/exports/comparison.html" &&
    echo "Saved review and comparison match"

Open the restored report offline and confirm **Action required / No**.
The restored directory contains saved reviews only. Keep the active store
intact. A local exercise cannot establish off-host recovery or browser trust.
