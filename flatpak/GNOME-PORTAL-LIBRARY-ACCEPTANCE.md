# GNOME preview: portal-to-library acceptance gap

The Wayland QA helper and the encrypted GTK smoke test exercise different
halves of the workflow. The folder demo validates selection and discards it;
the encrypted smoke opens a path it generated inside the test. Passing both
does not establish that a granted folder works with the private-library
adapter. The preview must continue to reject external library arguments.

## Gate for the smallest viable handoff

1. On a clean GNOME Wayland session, create a disposable private fixture using
   the existing private-library test setup. Run a **test-only** preview entry
   point. Give it neither real library paths nor a way to switch to one. Use a
   freshly generated fixture identity supplied by the QA harness independently
   of what the chooser returns. A fixture basename is a prompt, not identity.
2. Run the existing chooser within the installed preview Flatpak. Require the
   existing document-portal checks, then require a match to that one fixture
   before opening any library. Keep cancel, wrong selection and unsupported
   handoff as explicit no-open states. Do not fall back to a host path, copy
   contents to another library, or open a plain library if private validation
   fails.
3. First demonstrate on the actual portal how to keep the selected directory
   identity bound to the storage operations. The chooser currently returns a
   canonical Path, and the adapter and backend subsequently resolve paths
   independently. A successful selection or a second path comparison alone
   does not establish that identity stays bound. The candidate implementation
   should reuse an existing supported capability if it can preserve this
   identity; otherwise stop before calling the adapter. Neither a pathname
   convention nor additional Flatpak access is a substitute.
4. Verify existing encrypted save on the granted fixture, then reopen it
   independently and verify the written note. The adapter does more than
   display a folder: the test must show that the grant supports the existing
   backend's required write and replacement operations. Verify failed saves
   are surfaced, close/lock clears rendered data, and unsaved text remains
   unsaved. Leave inputs and outputs confined to fixtures.

## Acceptance evidence

| Check | Expected |
| --- | --- |
| Cancel, wrong empty fixture, missing/withdrawn grant | No adapter open and no prior library replaced |
| Matching fixture with insufficient write support | No claim of writable support; no fallback |
| Matching fixture with normal support | Real portal receipt, explicit private open, one save verified after independent reopen |
| Lock with an unsaved test edit | Reader and editable content cleared; reopened note is the last saved value |
| Running without a real GNOME Wayland session | Not accepted, even when headless smoke and package tests pass |

No public opening of real libraries, automatic recovery, sandbox override,
or change to the private-library format is part of this gate.
