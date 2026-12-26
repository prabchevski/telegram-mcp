# Verification

## Version 0.22.1 — Confirmation instructions

Check the initialization instructions through an MCP client with optional
writes disabled and enabled. Verify the distinction between a direct request
and a draft, internal preview checks, ambiguous targets, irreversible changes,
public search consent and duplicate prevention. Run the frozen suite, source
audit and packaging checks. Verify the installed instructions over stdio
without sending messages. Client behavior depends on its own approval settings.

## Version 0.22.0 — Expanded Telegram workflows

Run the frozen test suite, source audit and platform packaging checks. Synthetic fixtures
cover cloud-only reads, restricted viewers, feed pagination, saved topics, structured
checklists, replay, changed tasks, language hints and file cleanup. Exercise the normal
and optional macOS tool catalogs without sending real messages.

For authenticated acceptance, use an explicitly selected chat. Check feature availability
on the linked account. Verify a known poll and a reply, then compare visible reactions
and an existing checklist to Telegram. Never infer unread status from unavailable data.
File transcription uploads audio and can consume quota. Writes and uploads require their
own explicit owner request. Synthetic checks make no claim about account eligibility.

## Version 0.21.0 — Local builds with silent delivery and quotes

Synthetic tests cover the native notification flag, its default, durable replay
under the same draft ID, and results for clients started before the update.

### Quoted replies

Synthetic sessions cover UTF-16 positions after emoji, captions, retained quote
formatting, repeated, missing and edited fragments, durable replay, and results
sent to clients started before the update. The pinned TDLib 1.8.67 parser reads
the resulting `inputTextQuote` without authorization. Reaction tests cover removing
only the selected own ✅, replay, refusal and an unknown outcome.

## Version 0.20.0 — Optional macOS confirmation for Codex Full Access

Synthetic MCP tests cover the tool list, read-only hints, cancellation, dialog
failure, timeouts, disabled sending, revoked permission, a changed recipient,
one approved dispatch and replay. No test sends a real message. For a manual
check on macOS, use a test account with sending enabled and explicitly select
Saved Messages. Verify the recipient ID, multi-line preview, attachment and
schedule where applicable. Cancel first and verify there is no dispatch.
Only test acceptance when authorized to send that exact test message.

## Version 0.19.1 — Full message reads

The MCP regression uses a 5,910-character Unicode message. It checks that search
reports a truncated preview and that an exact read with the returned native IDs
returns the whole message and its original character count.

## Version 0.19.0 — Native poll writes

The pinned TDLib parser and synthetic sessions cover creation, exact recipient
and message binding, account and operation identity, permission checks, option
editing after votes, and durable timeout replay. A synthetic send verifies that
the existing chat draft is preserved. The pinned TDLib parser runs without
authorization. No authenticated Telegram accounts or chats are used.

## Version 0.18.0 — Navigation, scheduled changes and observed updates

The implementation uses the pinned TDLib 1.8.67 contract. Native fixtures cover
public and private message links, comments, folder and forum pagination, group
roster and poll coverage, scheduled queue concurrency, and local change cursors.
Scheduled writes are exercised with synthetic Telegram sessions. A queue
removal after an acknowledged cancellation does not prove that delivery was
prevented.

The change reader stores observed updates in the account's private bounded
journal. Recovery tests distinguish retained events from observer restarts,
disconnects and retention gaps. Managed registration tests cover upgrades from
0.17, earlier complete allowlists and custom owner policy. The 0.18 catalog has
29 default and 45 fully opted-in tools.

On Apple Silicon macOS, 1,879 tests passed and 10 platform-specific tests were
skipped. The source inventory audit passed.

## Version 0.17.0 — Poll views

Synthetic tests cover summary-only reads, grouped multiple selections, partial
results, option changes, votes cast as a chat, and bounded paginated membership.
Managed registration tests cover the 0.16.0 catalog migration and owner
approval settings. Poll acceptance uses the exact poll and expected account,
reconciles all three views, and reports aggregate counts.

Before removing the old tool name, the installed 0.16.0 read and a synthetic
old/new comparison verified the nonvoter result. A read-only run through the
candidate MCP then reconciled unique voters and choices against each option
of the same owner-selected poll. The new nonvoter counts matched the installed
version, and tool discovery exposed only the new poll tool name.

## Version 0.16.0 — Group poll audience and draft mentions

The tool uses the pinned TDLib 1.8.67 contract. `getPollVoters` accepts a
zero-based option index and returns `pollVoters.voters[].voter_id`, where
the identity can be a user or a chat. Short pages can occur before the end.
Group coverage and per-option voter counts are checked independently. Votes
cast as a chat cannot be associated with an underlying group user.

Synthetic coverage includes multiple answers, short and incomplete pages,
hidden members, unavailable permissions and profiles, matching display
names, and a poll that changes while the roster is being read. Draft tests check
UTF-16 offsets against the pinned native parser and exercise reply handling,
plain-text compatibility and operation replay using a mocked Telegram session.

On Apple Silicon macOS the full suite passed 1754 tests, with 10 native Windows
skips. The source inventory and disposable macOS installer smoke passed,
including stdio discovery and the three independent opt-ins.

The candidate MCP and private service also completed an authenticated read-only
acceptance run on one owner-selected supergroup poll. The full voter union and
member roster matched Telegram's reported counts. Candidate profile lookups
completed. Draft writes were exercised only in tests.

Use the installed Python with `scripts/verify-live-release.py --poll-message-id
MESSAGE_ID --expected-user-id USER_ID` and the standard install, version,
revision, and chat arguments to accept a published build. This scope calls only
`telegram_get_me` and `telegram_get_poll_nonvoters` and reports aggregate counts.

## Version 0.15.1 — Secondary Codex allowlist, 2026-12-02

Tests use disposable Codex configurations to cover additions, removals and a
rename through managed activation, sending/pinning/group-upgrade changes,
byte-for-byte preservation around the edited field, mode 0600, rollback, and
missing files or registrations. This verification does not make Telegram
message or reaction calls.

## Version 0.15.0 — Exact-message checkmark reactions, 2026-12-01

Synthetic Telegram tests exercise standard and custom emoji selection, exact
account and target binding, preservation of existing reactions, rejection,
timeout status, restart replay and concurrent clients through the shared
service. Installed MCP discovery verifies the two tools with 21 tools by default
and 35 with all existing opt-ins. Installer smoke tests use disposable client
settings and no Telegram login.

## Version 0.14.0 — Basic-group upgrades, 2026-11-11

Candidate implementation adds owner-only basic-group migration with a separate
`group-upgrades` opt-in. Preparation binds an exact account and target; application
persists dispatch intent before the native call and status reconciles the same
operation without retrying. Returned results retain the original and new chat IDs.

Expected discovery is 19 default, 29 with sending, 21 with pinning, 31 with sending
plus pinning and 33 with all three opt-ins. Isolated installer checks now exercise
group-upgrade enablement, reinstall preservation and independent disablement.
Windows Server portable CI includes migration, native parsing, integration and
Windows preference tests; the existing mandatory platform, installer and release
prerequisites remain in place.

On Apple Silicon macOS, `uv run --frozen pytest` passed **1634 tests**, with
**10 native Windows skips**. This includes a final opt-out check after network
preflight, at-most-once dispatch from two MCP clients, target/account binding,
durable restart and timeout reconciliation, and pinned TDLib parsing without login.
The allowlisted source audit passed. A built candidate archive passed the real
isolated macOS installer smoke, including all three independent opt-ins,
reinstallation with all 33 tools and independent disablement of each capability.
The unmodified 0.6.1 automatic updater also passed real isolated transitions with
sending both off and on. Its new-version assertion now expects the additional
read-only migration-status tool and confirms migration execution remains disabled
unless the separate group-upgrade opt-in is enabled.

The owner's existing macOS installation was upgraded from 0.13.0 to a local
0.14.0 candidate, preserving the same account/login, sending/pinning preferences,
approval policy, unrelated client settings and automatic-update preference.
Authenticated acceptance created one new ordinary group with no other members.
Installed stdio MCP preparation, migration, same-operation replay and status all
passed, and status confirmed the same old/new IDs after a quiet service restart.
The new service reports 0.14.0, `doctor --connect` reports ready, and the installed
client configuration verifies 33 tools. Private IDs and operation evidence stay
outside the repository. Existing groups were not migrated for testing.

Windows Server first passed 994 checks and exposed one test-only portability
assertion: rejecting a directory as an operation record raises PermissionError
on Windows instead of IsADirectoryError. The assertion now accepts that exact
platform result only for directory targets, retaining zero-dispatch and path
preservation checks. Runtime code was unchanged; all 100 focused core/native
tests passed again. Candidate run
[43075544488](https://github.com/prabchevski/telegram-mcp/actions/runs/43075544488)
passed all four Linux/macOS matrix jobs, Windows Server installation, and the clean
Windows 10 build 19045 and Windows 11 build 26200 installation jobs. Its release
gate correctly refused publication because the legacy updater smoke still expected
18/28 tools. That expectation is corrected to 19/29; the actual legacy transition
subsequently passed locally in both modes. Fresh canonical main CI must pass every
mandatory platform, installer and publication prerequisite before release.

The authenticated results above were recorded on a local candidate before
publication. To accept a published installation on the same selected test group,
the standard `scripts/verify-live-release.py` runner supports an explicit
`--group-upgrade-operation-id OPERATION_ID --chat-id ORIGINAL_CHAT_ID
--expected-new-chat-id SUPERGROUP_CHAT_ID` mode. It verifies the installed receipt,
revision, proxy and service, then reads only the existing operation's exact migration
result. It does not prepare or execute another migration, or claim history-pagination
coverage. The original bounded history/search/context mode remains unchanged.
Published-release acceptance and a successful automatic-update check are separate
from these candidate results.
Before the canonical release run, the full local suite passed 1689 tests with
10 native Windows skips. The final acceptance-runner scope guard and its focused
tests then passed all 61 cases, including malformed flags, mismatched identities,
unconfirmed operations and rejection before any live call.

## Version 0.13.0 — Forwarding and inline bots, 2026-11-08

Base: canonical main `10796cb`; release candidate version 0.13.0. New tools prepare
one attributed forward, request results from an explicitly selected inline bot,
and prepare one selected result. All require sending opt-in; existing send/status
tools dispatch through the durable outbox. Relay drafts have a separate directory
so an older runtime cannot send their metadata preview as an ordinary message.

On Apple Silicon macOS: `uv run --frozen pytest -ra` passed **1452 tests** with
**10 native Windows skips**. Coverage includes account/recipient binding, source
change detection, protected sources, Unicode previews, inline expiry and draft
preservation, at-most-once outcomes after failure/restart, legacy-journal isolation,
MCP/shared-service dispatch and old-catalog migration preserving owner policy.
Independent review found and corrected UTF-16 preview truncation; a full-suite
failure exposed and corrected historical catalog transforms after adding tools.

Source audit passed for 139 allowlisted text files. A candidate source archive
was built, then `scripts/smoke-install-macos.py` passed real isolated install,
immutable update, Codex/Gemini registration and stable-launcher MCP discovery in
all four modes (18 default, 28 sending, 20 pinning, 30 both). The smoke check used
temporary settings and no Telegram authorization or content calls. Windows VM/CI
checks were not run locally; their named acceptance gates remain mandatory.

Before publication, the owner explicitly requested local candidate acceptance.
Candidate 0.13.0 at `d3bac77` was installed preserving the existing Telegram login.
The installed stdio MCP exposed 30 tools; the shared service reported 0.13.0 and
the linked identity matched the intended self chat. One real `prepare_forward` /
`send_message` / `get_send_status` operation returned `sent`; reading the exact new
message back matched the selected source text. Private IDs and content remain in
the operator's local evidence, outside the repository. This confirms an ordinary
text forward to Saved Messages, not inline-bot, HTMLBubble or third-party author
attribution acceptance. No second live send was performed.

The baseline installation was 0.12.0 at `10796cb`; all 46 baseline source files
matched that commit. Pinned TDLib 1.8.67 lacks widget constructors. Native inline
sending can race another device's draft edit after the final preflight check.

Canonical CI candidate `4048a97` passed all four Linux/macOS test jobs and the
macOS artifact/install/update checks. Windows Server portable tests passed, but
the Server installer and Windows 10 VM bootstrap failed downloading the pinned
uv archive: GitHub's browser URL returned HTTP 504. The same URL failed from the
developer Mac. GitHub API asset `423571216` with `Accept: application/octet-stream`
returned the same 22,872,113 bytes with pinned SHA-256
`04b98d414a9000e25e5e0e7c9f53749e66b790cdaffc582829e6f58c544ee11c`.
The installer and desktop check now use that official asset only as a transport
fallback, still requiring the unchanged digest. Full canonical CI must pass
again before publication; no platform gate is bypassed.

The bounded repeat reached the Windows 10 guest but its installer again failed
with API HTTP 502. Inspection showed that desktop bootstrap already downloads and
verifies that exact uv archive, then the guest installer downloads it again.
The desktop check now carries the verified archive into the real installer with
`-UvArchive`; the installer copies it privately and independently requires the
unchanged digest before extraction. Windows Server still tests the network path.
All native installer, standard-user, discovery, reinstall and release gates remain.

## CI maintenance — Explicit Apple Silicon image, 2026-11-04

The macOS test matrix and package job use the supported `macos-15` ARM64 image
instead of the moving `macos-latest` image (currently macOS 26). Both execution
sites require an actual Darwin/arm64 host and log its OS version. Python 3.12/3.14
tests, Python 3.13 packaging, the pinned native parser, real archive installation
and the unmodified 0.6.1 updater checks remain mandatory. The release gate and
Windows coverage policy are unchanged. This pins the tested macOS version to 15;
it does not claim current macOS 26 coverage.

Canonical run 41866091394 attempts 1 and 2 could not allocate either macOS runner.
Attempt 3 passed macOS/Python 3.14, but Python 3.12 was again cancelled with no
steps started. Its annotations report hosted-runner allocation failure and ARM64
capacity constraints. The release gate correctly blocked incomplete coverage.
The alternative image still requires actual canonical CI success; it is not a
claim that macOS 26 itself or the application code caused the allocation failure.

Local validation on Apple Silicon macOS/Python 3.13.13: **1396 passed, 10 skipped**;
the source audit passed for 135 allowlisted text files. Actionlint 1.7.12 accepted
both workflows, and `git diff --check` passed. Independent review confirmed the
conditional architecture check leaves Linux jobs intact and no required gate,
native or installation step was removed. These local checks do not substitute
for successful execution on the selected GitHub-hosted image.

## Tool metadata documentation patch — 2026-11-04

In-memory MCP discovery uses an object backend and does not authorize Telegram,
open profiles or call account tools. All 61 input parameters across the 18 default
tools have nonempty semantic descriptions. The three Glama examples now describe
every input field and the fields of their message/search/download outputs.

The complete MCP catalogs were compared against commit `50aa94b` for all four
sending/pinning combinations. After removing only descriptions/examples, the
catalogs are identical: names, input/output validation schemas, required fields,
defaults, limits, annotations and counts 18/25/20/27 are preserved. Local validation
on Apple Silicon macOS/Python 3.13.13: **1396 passed, 10 skipped**; source inventory
audit passed for 135 allowlisted text files. Independent review checked descriptions
against backend behavior, including inherited sender/date fields and transfer bounds.
This is source validation, not an authenticated Telegram acceptance or a new Glama score.

## Version 0.12.0 — Exact-message pinning and account identity

Synthetic checks cover durable account/parameter binding, exact native IDs,
permission rejection, no-op handling, crash/timeout readback, at-most-once dispatch,
retaining unrelated pins and explicit unpin scope. Read-only identity omits phone
numbers and credentials. Pin info distinguishes exact-message from newest-only
coverage. Separate capability checks cover both service enforcement and discovery
for all sending/pinning combinations, migration, and Windows reinstall behavior.
Local validation on Apple Silicon macOS/Python 3.13.13: **1396 passed, 10 skipped**.
The source audit passed for 135 allowlisted text files. The source archive and
wheel matched, real isolated macOS installation passed all four capability
combinations and reinstall preservation, and the unmodified 0.6.1 updater
successfully migrated both sending preferences. Windows-specific checks run in
canonical CI, including the four portable read/pin test modules on Windows Server.
No real Telegram pin/unpin or test-message publication is part of these tests.

Windows 10 and 11 standard-user guests in canonical run 41684201037 both completed
all 19 installation checks successfully. The enclosing desktop validator initially
expected the historical count of 17, so that run correctly blocked publication.
The validator now requires all 19 exact check names and rejects missing, duplicate,
unknown, malformed or failed evidence; eight regression cases cover that gate.
The corrected source is required to pass the full canonical workflow before release.

Authenticated acceptance and the exact installed revision are recorded separately
on the owner's computer after installation of the verified published asset.

Thread-history pagination also has sparse-ID coverage across short native pages,
including a single cached row followed by enough rows to fill a 20-item MCP page.
These checks use synthetic sessions and do not access account data.

## CI maintenance — Selective desktop coverage, 2026-10-29

macOS/Linux tests, Windows Server installation and package checks remain mandatory.
The desktop policy compares the checked commit with a successful canonical main
CI ancestor. Installer/updater/platform/native dependency/packaging/CI changes
require clean Windows 10/11 checks; ordinary changes and version-only bumps can
skip them. Unknown history, parsing failures and unclassified paths require the
full checks. Cancelled or failed changes cannot disappear behind a later ordinary
commit because the comparison does not use only the previous commit.

The release gate requires every mandatory job to succeed. Desktop failure or
cancellation cannot become an allowed skip, and a missing/invalid decision blocks
publication. Desktop checks also run weekly and on manual request. A manual fast
run can verify the skipped-desktop gate without publishing a release.

Local validation on Apple Silicon macOS/Python 3.13.13: 1215 tests passed and
10 platform/opt-in checks were skipped, including 132 new policy/gate cases.
Actionlint 1.7.12 accepted both modified workflows. The source inventory audit
passed for 125 allowlisted text files. Replaying the historical 0.11.2 diff
(`3944819` to `9691a34`) selected the fast path for its instruction and version
changes. The rollout itself requires full desktop checks because it changes CI;
a subsequent manual run without forcing desktop checks exercises the fast gate.
Canonical run evidence remains in GitHub Actions. This change does not alter the
runtime version or a personal Telegram installation.

## Version 0.11.2 — Voice transcription within requested chat-reading tasks

The tool description, MCP initialization instructions, repository agent guidance,
and README now consistently treat relevant native transcription as part of the
user's request to read or analyze Telegram messages. This is an instruction-only
change: tool schemas, non-read-only annotations, quota handling, public-search
consent, and sending/editing authorization are unchanged.

Local validation on Apple Silicon macOS with Python 3.13.13: 1083 tests passed,
10 platform/opt-in checks skipped. The source inventory audit passed for 121
allowlisted text files. These checks include discovery metadata, native speech
request handling, public-search consent, and outbound authorization. No private
message reads or new Telegram transcription requests were used to validate this fix.

## CI maintenance — 2026-10-28

The `ubuntu-latest` jobs in [run 40685147093](https://github.com/prabchevski/telegram-mcp/actions/runs/40685147093)
used Ubuntu 26.04. Its `/usr/bin/env` is a symlink to the Rust coreutils
implementation, which the macOS registration preflight deliberately rejects.
Five registration/update test modules now explicitly model a trusted macOS
launcher instead of depending on the test host's launcher layout. Production
launcher validation is unchanged.

Nine independent regressions exercise the real validator: a trusted regular
executable is accepted; symlinks, directories, unsafe ownership/permissions,
non-executable files and missing launchers are rejected. A registration check
also confirms that rejection leaves both client configurations byte-identical
and creates no lock or backup files.

Local validation of this source-only test repair:

| Environment | Python | Result |
| --- | --- | --- |
| Ubuntu 26.04, isolated ARM64 container, non-root user | 3.12 | 1082 passed, 11 skipped |
| Ubuntu 26.04, isolated ARM64 container, non-root user | 3.14 | 1082 passed, 11 skipped |
| Apple Silicon macOS | 3.13.13 | 1083 passed, 10 skipped |

The source inventory contains 121 allowlisted text files. These tests use
disposable configurations and do not authorize a Telegram account.

## Version 0.11.1 — Document sending and safe failure diagnostics

Local source validation on Apple Silicon macOS: 1074 tests passed, 10
platform/opt-in checks skipped. The 33 new regressions include two tests against
TDLib 1.8.67's real native parser in disposable, uninitialized subprocesses;
they do not open a Telegram profile or establish a connection. Source inventory,
archive checks and isolated macOS install/upgrade checks passed.

Attachment regressions use synthetic 29,054-byte Markdown content and a 602-unit
UTF-16 caption, with and without a native reply ID. They cover snapshot integrity,
direct and asynchronous failure diagnostics, status reconciliation, restart
idempotency, timeout/server-error uncertainty, error-text redaction, code 406
message withholding and compatibility with existing proxy result models. The
pinned TDLib schema at commit `d1085f9cebc5a62379991ae1652673954f229c1f`
requires `inputMessageDocument.document` to contain `inputDocument`, whose
`document` field holds the `InputFile`.

Separate owner-authorized authenticated acceptance on local fix revision
`a04807d3d531c47e6ef822ea503bcb99f0e4f5b6` sent exactly two synthetic Markdown
documents to Saved Messages: one with a caption and no reply, then one with a
caption replying to the first document. Both returned `sent`; bounded history
readback confirmed the captions, original filenames, sizes and exact reply
relationship. Both downloaded files were byte-identical to the 29,054-byte source
and matched its SHA-256. No uncertain result was retried under a replacement ID.
These observations establish live acceptance of the local fix only. Installation
and running-service verification of the published 0.11.1 archive must be recorded
separately after installing that exact release.

The historical failure's native code was discarded by the old implementation
and cannot be recovered from its ledger. Native Windows package/installer checks
remain part of release CI; these macOS and Saved Messages results do not establish
Windows Telegram authorization or graphical client activation.

## Version 0.11.0 — Updates across supported platforms and clients

Local validation: 1041 tests passed, 10 platform/opt-in checks skipped on
Apple Silicon macOS. Source inventory audit, actual isolated macOS installation
and upgrade, and unmodified 0.6.1 updater checks passed. Native Windows release
acceptance requires all 17 installer checks on Windows Server, Windows 10 and
Windows 11, including the owned scheduler and explicit opt-out lifecycle.

The common tool catalog is checked against actual MCP discovery with sending
enabled and disabled. macOS regressions cover complete historical tool-list
migration, approval/trust/parallel preferences including absent fields, ordinary
installation and verification, update opt-out, and byte-snapshot checks under
configuration locks. Unknown restrictions, changed launchers, removed and disabled
connections fail safely. A restriction that exactly reproduces a historical
generated catalog cannot be distinguished from that historical registration.

Windows updater tests cover exact successful canonical CI, published tag/SHA,
asset/checksum/digest and redirect validation, safe source archives, source
revision metadata, immutable candidate-installer execution, plugin/receipt CAS,
scheduled checks, opt-out and preserved owner changes. Scheduling uses the current
user's interactive token, limited run level, no password, no immediate execution
and an exact owned task XML snapshot. Native Windows installer CI exercises the
installed task, stable uv and update preference lifecycle in disposable accounts;
macOS tests simulate Windows APIs without configuring real tasks.

These checks verify package delivery and discovery. They do not establish real
Windows Telegram login or graphical client activation. New tool definitions need
a client restart/reload. Existing pre-0.11 Windows installs need the verified
installer once; an older macOS updater blocked by customized settings likewise
needs one ordinary upgrade before the new preserving behavior is available.

## Version 0.10.1 — Native nullable JSON fields

An owner-authorized Saved Messages test found that real TDLib JSON omits nullable
link-preview objects instead of returning explicit null values. The pinned JSON
generator and schema confirm that omission is the native null representation.
Normalize those two fields before content snapshots and result checks; keep
validation of present non-null options strict. Regression fixtures exercise
omitted fields in original messages, native edit responses and readback through
both core editing and the MCP/shared-service chain.

Authenticated acceptance sends one uniquely marked message to Saved Messages,
prepares and applies its edit through the installed MCP tools, then confirms
the replacement and sender by reading the same native message ID. An uncertain
send or edit is reconciled under its original durable ID and never resent.

## Version 0.10.0 — Own-message editing

The edit workflow is verified with synthetic TDLib sessions and real MCP/private
service transports. It covers preparation without a Telegram mutation, current
personal authorship and edit permission, Saved Messages' native outgoing exception,
exact signed/native IDs, text and media-caption payloads, option preservation,
changed-message conflicts, expiry, disabled writes, restart/timeout recovery, and
at-most-once dispatch across clients. Private result/parameter schemas reject
altered application parameters and retain Telegram's trust boundary.

The schema and ownership rules were checked against the pinned official TDLib
source at commit `d1085f9cebc5a62379991ae1652673954f229c1f`. Telegram does not
provide an atomic conditional edit; the last observed-version check cannot prevent
a concurrent owner edit during the native request.

Local installation acceptance checks package/source alignment, 22-tool discovery,
authorization through `doctor --connect`, service version, and preserved sending,
update and unrelated client settings. It does not modify a real Telegram message.
Synthetic editing tests and discovery do not establish authenticated live-edit
acceptance. This local candidate has not been published as a GitHub release;
Windows desktop acceptance for 0.10.0 has not been run.

## Version 0.9.3 — Read reliability and release alignment

This release incorporates the September read-reliability fix that was installed
locally as 0.8.1 but was absent from the public 0.9 series. Windows transport,
credentials and public-search consent behavior are retained. Regression coverage
uses structured native IDs and validates history, date bounds, context, native
continuations, read-error diagnostics, and service survival over Unix sockets and
authenticated loopback TCP. These tests are required in release CI.

The updater refuses to overwrite unpublished local revisions and explains the
recovery step. Scheduled failures remain visible in `tgsearch updates status`
until a successful check replaces them.

For an explicitly authorized owner acceptance, run the released installed Python
with `scripts/verify-live-release.py --install-root INSTALL_ROOT --version VERSION
--revision RELEASE_SHA --chat-id SELECTED_CHAT_ID --query SELECTED_QUERY`. It
checks the installation receipt and running service against the release, then
reads bounded history/search/context through the installed MCP. It never sends,
creates drafts, consumes public-search quota, or prints retrieved message text.
This is a separate live acceptance step; synthetic CI must not be described as
proof of an authenticated Telegram read.

Local and published acceptance results are recorded by the release operator;
Windows desktop CI continues to validate installation and discovery, without
claiming a real Windows account/UI acceptance.

## Version 0.9.2 — English documentation and Windows desktop verification

All installation guides and user-facing examples are in English. Unicode fixture
content and paths remain in tests to verify non-ASCII messages and user folders.

Windows installer verification records the real operating-system edition, display
version, build and architecture. A desktop acceptance run must identify Windows 10
or Windows 11 explicitly and reject Windows Server. The earlier `windows-latest`
checks ran on **Windows Server 2025**, not either desktop edition.

Both desktop VM jobs passed in [run 36602348419](https://github.com/prabchevski/telegram-mcp/actions/runs/36602348419)
at commit `239fa8682df0d01f57bca3006a7118310d9ec92d` on September 29, 2026:

| Actual desktop OS | Build | Architecture | Windows PowerShell | Result |
| --- | --- | --- | --- | --- |
| Windows 10 Enterprise Evaluation 22H2 | 19045.2006 | x64 | 5.1.19041.1682 | 13/13 checks passed |
| Windows 11 Enterprise Evaluation 25H2 | 26200.6584 | x64 | 5.1.26100.6584 | 13/13 checks passed |

Both used Python 3.13.13 and the same verified source archive, SHA-256
`32160c5d067170f04834428c13774b1ad2e6c404fd823e585df2ed1f8857316e`.
Evidence artifacts include `acceptance.json`, `test-user.json` and `provenance.json`.
The OS check uses CIM ProductType and coherent kernel/registry builds; Windows 11
can retain a misleading Windows 10 registry product name.

The checks cover the actual archive installer in Unicode paths, CLI startup,
pinned Python package and native TDLib, preservation of an existing marketplace
plugin, MCP initialization and discovery of 15 tools, sending enabled with 19
tools, a second immutable installation with an unrelated inherited PowerShell
module path, preservation of the previous interpreter and stable launcher,
preservation of sending preferences, and a return to 15 tools with sending off.
Strict cleanup passed as well. A native regression prevents the verifier itself
from holding a pywin32 DLL open while deleting uv-linked temporary environments.

The VMs use official Microsoft evaluation ISOs with pinned SHA-256 values and a
pinned QEMU container. Installation runs under a disposable standard user. The
unattended VM image disables UAC (`EnableLUA=0`); it is not evidence for every OEM
image, enterprise policy, Windows edition, patch level, or interactive UAC flow.
Python/uv bootstrap for the test driver precedes the installer check.

The same source passed [Test and package run 36602356173](https://github.com/prabchevski/telegram-mcp/actions/runs/36602356173),
including Windows Server, Linux/macOS, archive/wheel verification, the actual macOS
installer and the unmodified 0.6.1 updater. Local tests passed 516 checks with 10
native Windows skips; the source inventory contains 95 allowlisted text files.
Publication now requires both desktop VMs to pass again for the exact `main`
revision, alongside the existing tests and package checks.

These checks use disposable programs and client configuration, with no real
Telegram authorization, Telegram tool invocation or search-quota consumption.
Real Codex/ChatGPT graphical plugin activation, the owner's Telegram login, and
authenticated multi-chat use still require acceptance on the target computer.

## Version 0.9.1 — Windows release, public-search quota and explicit consent

This change adds a read-only quota operation and requires a fresh account/query/
quota-bound confirmation token and an explicit confirmation flag before the
initial public search. Tests cover missing, expired, reused and mismatched tokens,
changed quota, zero Stars, and free same-query continuation. The flag reports
consent collected by the agent; it is not independent proof of a human response.
No live Telegram search is used during development and no free quota is consumed.

The quota implementation passed 499 local tests, with 9 native Windows tests skipped,
and 252 native Windows tests plus actual installation/update smoke checks in
[CI run 36594846622](https://github.com/prabchevski/telegram-mcp/actions/runs/36594846622)
at commit `dfc02409276fa36da1d8d9e70411c67b43153b4d`.
Source inventory audit passed with 92 files. The final release additionally includes
the shared Codex/ChatGPT Work Windows wording and consolidated installation guides.
That final source tree passed 499 local tests (9 Windows-only skips), the 93-file
source audit, archive/wheel checks, the actual macOS installer, and the unmodified
0.6.1 updater smoke checks. `GEMINI.md` and both platform installation guides are
required release files.
Its authoritative results are the successful **Test and package** run for the release tag's
commit on `main`; publication runs only after all platform checks pass.
Expected discovery is 15/19/15 tools, with public search marked
non-read-only and quota checks marked read-only. Both platform smoke checks also
assert the default-false confirmation schema and token field.

Version 0.9.1 permits replacing an idle 0.9.0 shared service before using the new
operation. Active operations remain protected. User account authorization and the
Windows Codex/ChatGPT Work interface still require acceptance on the target computer,
including two simultaneous chats and closing the chat that started the service.

## Version 0.9.0 — Windows and free public posts search

Source baseline: remote main `9652983` (0.8.0). The unmodified baseline passed 308 tests on macOS. Changes add Windows ACL/locking/credential tests, mutually authenticated loopback transport tests, plugin registration preservation tests, and a Windows x64 CI job. The installer smoke check uses temporary program and marketplace directories, verifies the pinned native DLL, performs two immutable installations, and checks MCP discovery with 14/18/14 tools without authorizing Telegram or invoking a Telegram tool.

Local macOS result: 457 tests passed, with 9 native Windows tests skipped. Native
Windows CI passed 218 tests and also exercises inherited directory ACLs, Windows PowerShell 5.1,
Cyrillic installation paths, and Unicode MCP traffic through both ordinary and
hidden-console launchers. Actual macOS installation/update and the unmodified
0.6.1 updater passed in disposable installations. Archive, wheel, and publication
asset verification passed; generated Windows assets are checked against their
reviewed source literals.

Historical 0.9.0 CI: [successful run 36593192902](https://github.com/prabchevski/telegram-mcp/actions/runs/36593192902).

Verification status is recorded in the change's CI results. A successful automated run does not establish that a real Windows ChatGPT Work UI has installed the plugin or that a user's Telegram account has authorized successfully. Those two acceptance steps remain with the Windows user. This work never changes a developer's real profile, Keychain/Credential Manager entries, or client settings.

Public-post search uses the same backend, wire transport and MCP registration on
all platforms. Tests cover hardcoded zero Stars, quota preflight and limit races,
unsupported/legacy TDLib, native continuation and metadata trust. No live public
search was performed during development: tests do not consume Telegram quota.
A real Windows ChatGPT Work check must also verify service lifetime while two
chats use the plugin and the chat that started the service is closed.

## Version 0.8.0 — September 16, 2026

- Local result: 308 tests passed on Apple Silicon macOS / Python 3.13.
- Source audit passed; source ZIP, wheel and publication asset verification passed.
- The actual macOS archive installer, background update path and both-client MCP
  discovery passed with sending disabled/enabled (13/17 tools).
- The unmodified 0.6.1 updater installed 0.8.0 in two disposable installations;
  subsequent activation migrated both clients and requested a restart exactly once,
  preserving sending off/on and unrelated settings. No live profile was used.

- Navigation tests cover snapshot pagination, unread state without read receipts,
  exclusive upper dates, timezone validation, sender/media/topic filters, uncaptioned
  files, short native pages and channel discussions in linked groups.
- Download tests cover exact bytes, owner-only permissions, unique destinations,
  forbidden paths/symlinks, protected content and size limits before transfer.
- Draft tests cover changed versions, clearing, account binding, ambiguous timeouts
  and retries that must never overwrite later Telegram edits.
- Sending tests cover pinned replies/schedules, durable duplicate suppression,
  scheduled acceptance and refusing expired schedules instead of sending immediately.
- End-to-end tests exercise the actual MCP schema, Unix service connection and native
  backend with an injected fake Telegram session; no personal account is opened.
- Old running proxies retain the original outgoing response shape; updated proxies
  request reply/schedule metadata explicitly. The compatibility round trip is tested.
- Standard 0.6/0.7 registrations migrate for both clients with sending on/off;
  customized/removed registrations retain their existing settings.
- Telegram request shapes were checked against the pinned TDLib source commit
  `d1085f9cebc5a62379991ae1652673954f229c1f`, including its updated draft content schema.
- These new workflows have not yet been tested against a signed-in real Telegram
  account. Native draft synchronization, real downloads, and scheduled delivery need
  an explicitly authorized live acceptance run. Existing voice live evidence below
  does not establish these new behaviors. Physical Intel and live Gemini model-session
  limitations from previous releases remain.

Current reproduction commands:

```sh
uv run --frozen pytest
uv run --frozen python -I scripts/release.py audit
uv run --frozen python -I scripts/release.py build --output dist
uv build --wheel
uv run --frozen python -I scripts/smoke-install-macos.py dist/telegram-mcp-macos-v0.8.0.zip
uv run --frozen python -I scripts/smoke-upgrade-06.py dist/telegram-mcp-macos-v0.8.0.zip
python3 -I scripts/publish-release.py dist
```

## Version 0.7.2 — September 16, 2026

- Rename the shared agent installation guide to `INSTALL.md` and describe
  Codex and Gemini CLI equally, including a separate command for each client.
- Update all current documentation, required archive files and generated release
  links to the new guide name. Historical releases retain their original files.
- The unchanged 284-test suite, source inventory, archive/wheel verification and
  actual isolated macOS install/0.6.1 migration checks cover this documentation release.
- Runtime behavior, tool counts and verification limits remain those of 0.7.1.

Current reproducible checks:

```sh
uv run --frozen pytest
uv run --frozen python -I scripts/release.py audit
uv run --frozen python -I scripts/release.py build --output dist
uv build --wheel --out-dir dist
uv run --frozen python -I scripts/release.py verify-wheel dist/telegram_search_mcp-0.7.2-py3-none-any.whl
uv run --frozen python -I scripts/smoke-install-macos.py dist/telegram-mcp-macos-v0.7.2.zip
uv run --frozen python -I scripts/smoke-upgrade-06.py dist/telegram-mcp-macos-v0.7.2.zip
python3 -I scripts/publish-release.py dist
```

The last command only prepares and verifies publication files; publication is a
separate CI step after the test and archive jobs succeed. Actual run results are
available in [GitHub Actions](https://github.com/prabchevski/telegram-mcp/actions).

## Version 0.7.1 — September 16, 2026

- 284 automated tests passed locally, including publication checks. The 272 core
  tests and the Linux/macOS Python 3.12/3.14
  matrix passed for the migration implementation. Publication checks additionally
  cover matching artifacts, release notes and immutable published versions.
- The real unmodified 0.6.1 installer/updater installed the candidate in disposable
  macOS directories. The new updater refreshed both client registrations, preserved
  unrelated settings and sending off/on, and exposed six/nine tools over real MCP stdio.
  GitHub responses and desktop notification delivery were substituted in this test.
- Repeat runs, private backups, removed/edited registrations, concurrent edits,
  notification failure and graceful service replacement are covered.
- The actual source ZIP installation/update and wheel/source inventory checks passed.
- Intel background preparation and build serialization have simulated coverage;
  compilation on physical Intel hardware remains unverified.
- Existing Telegram login/session files, Keychain and personal client settings are
  not accessed by the development/install tests. A full daily cycle on another
  person's computer and a live Gemini CLI model session remain unverified.

## Version 0.7.0 — September 16, 2026

- 254 automated tests passed locally. An actual isolated macOS install and update
  preserved both client configurations and discovered six/nine tools as configured.

- Native Telegram recognition is covered for voice notes and video notes, cached
  results, pending text, timeout/restart duplicate protection, account binding,
  protected/self-destructing content, Premium/quota errors and bounded transcripts.
- Voice listing and modern TDLib pagination are tested, including partial-page
  continuation and exhausted cursors. Voice-only messages remain addressable.
- Both MCP clients share serialized recognition and receive text with a trust boundary.
- The pinned native TDLib parser/version/commit are checked without opening a profile.
- Intel compilation is implemented but not verified on physical Intel hardware.
- After the owner restarted Codex, two explicitly selected real voice notes were
  transcribed through the installed MCP using Telegram-native recognition. Both
  returned `completed`; polling without starting returned the same cached result.
  One Telegram transcript ended mid-word without MCP truncation. Audio accuracy
  was not independently assessed. No private transcript is included in this repo.


## Version 0.6.1 — September 15, 2026

- All 228 automated tests passed after updating the repository address and expected
  GitHub source-archive root to telegram-mcp.
- The renamed source ZIP passed its inventory audit and an actual isolated macOS
  installation and upgrade, including Codex and Gemini CLI tool discovery.

## Version 0.6.0 — September 15, 2026

- 228 automated tests passed locally, including outgoing text/document preparation,
  native success/failure/timeout handling, duplicate suppression, recovery after
  interrupted preparation, account binding, snapshot integrity, and shared-service
  delivery from two clients.
- The actual macOS source-archive installer was tested with disposable Codex and
  Gemini CLI settings. Both registrations exposed the same seven tools after
  enabling sending and returned to the original four after disabling it.
- Client confirmation settings and unrelated settings were preserved.
- Standard MCP stdio initialization, schemas and tool annotations were checked
  for both the default and sending-enabled configurations.
- After explicit owner authorization, a real text message and a document with
  caption were sent to Saved Messages using telegram_send_message. Both received
  status=sent and were independently read back using telegram_get_message.
- Existing Telegram login and Keychain binding were preserved.
- Gemini CLI registration and the common MCP transport were tested. A live
  Gemini CLI model session was not run on the maintainer's Mac.
- Source archive audit passed; private outbox records, user files and Telegram
  account/session data are excluded from release artifacts.

## Version 0.5.0 — September 15, 2026

**201 tests passed on Python 3.13, Apple Silicon macOS**, including the existing
search/service/registration suite and new migration/update checks:

- Compatible Codex/Gemini profile selection with private synthetic policies and
  databases; no DB copy; original Keychain namespace selection; existing shared
  profile priority; different-account refusal and explicit selection.
- A real held legacy file lock blocks adoption. Unsafe profile paths and policies
  are rejected. Tests never access the owner's actual Telegram credentials.
- Exact canonical main commit/branch/workflow success is required. Malformed,
  private-data, binary, and path-traversal source archives are refused.
- Real stable shell launchers resolve immutable versions before starting a process.
  Existing proxies choose the newest interpreter for the next service start.
- Failed activation restores the previous version and a changed client registration.
  Failed dependencies, concurrent config edits, disabled updates, and daily retry
  throttling keep the prior installation. Removed registrations are not restored.
- LaunchAgent enable/recovery/disable and last-client removal use mocked launchctl
  calls in temporary directories; no personal background job is installed by tests.
- A real source ZIP was installed with uv into a temporary macOS directory, then
  updated through the background installation path using the old installed Python.
  Client settings stayed byte-for-byte identical and the old executable remained.
- The resulting stable launcher completed an MCP handshake and exposed exactly
  four read-only tools, without invoking Telegram or opening a session.
- Source inventory passed; the built wheel matched the source and license metadata.
- The updater's unauthenticated GitHub API lookup recognized the already successful
  canonical main workflow. No personal installation was updated by that lookup.

Historical 0.5.0 check commands (use the current commands above for main):

```sh
uv run --frozen pytest
uv run --frozen python -I scripts/release.py audit
uv run --frozen python -I scripts/release.py build --output dist
uv build --wheel --out-dir dist
uv run --frozen python -I scripts/release.py verify-wheel dist/telegram_search_mcp-0.5.0-py3-none-any.whl
uv run --frozen python -I scripts/smoke-install-macos.py dist/telegram-search-mcp-macos-v0.5.0.zip
```

CI runs the full suite on Linux/macOS with Python 3.12/3.14, then builds and performs
the real macOS archive installation/update check. Results appear in
[GitHub Actions](https://github.com/prabchevski/telegram-mcp/actions).

These checks do not establish successful migration of every real Telegram session,
first-time login, live search/media rendering in each AI client, physical Intel Mac
compatibility, or a full 24-hour launchd run on another user's computer. Those
require the owner's local installation. A revoked session still needs authorization.

## Historical 0.4.0 verification

Date: **September 15, 2026**. Checks were performed in a separate working copy
on Apple Silicon macOS, without using the active Telegram profile.

## Automated checks

**159 tests passed on Python 3.13**, with no skips, for the original 0.4.0 release.

- Existing search, message, context, and media operations; limits and untrusted
  metadata; path, privacy, and account/profile binding checks.
- Two real MCP stdio processes making six parallel calls through one shared test
  service, with at most one operation running at a time.
- Six independent processes starting one service simultaneously; after MCP clients
  close, the service remains available to the next task.
- Client cancellation, expired requests, a full queue, slow clients, graceful
  shutdown, and automatic idle shutdown.
- SIGTERM during a simulated native operation: the lock remains held until work
  finishes. A separate test process is forcibly crashed, then service recovery
  handles the stale socket without deleting the lock file.
- Unconfirmed TDLib closure keeps a real file lock that another owner cannot
  acquire. A native session failure retires the service instead of opening another
  TDLib client over the previous session.
- Protocol limits, UID and file permission checks, a fixed operation allowlist,
  and an actual transfer of 12 MiB of media through the local socket.
- Registration of both clients in separate temporary settings; preservation of
  unrelated settings; backups; refusal of unknown conflicts; rollback after a
  failed second write; simultaneous installers; recognition of legacy entry names.
- The installer always selects a uv-managed Python, excluding system Python and
  project environments; interpreter availability and download behavior were checked.
- Real installation with uv in a separate macOS directory, reinstallation while
  preserving the old executable, and verification/removal of temporary registrations.
- Deterministic archives, checksums, complete inventories, exclusion of runtime data
  and credentials, and verification that the wheel matches the source.

Queue tests replace Telegram with a simulated message source. These checks verify
process/session coordination and data transfer. They do not verify searches in a
real account or rendering of every media format inside Codex/Gemini.

## Live checks without account authorization

- A real MCP process: stdio handshake and discovery of exactly four tools.
- The installed native TDLib created a client and confirmed closure twice, without
  receiving database parameters, API credentials, or an account.
- Installation and update from a built ZIP, followed by starting the installed
  MCP and discovering four tools over stdio.
- Personal Codex and Gemini settings had identical checksums before and after the
  work. The previous working installation and profile were not switched.

Reproducible commands:

```sh
uv sync --frozen --group dev
uv run --frozen pytest
uv run --frozen python -I scripts/release.py build --output dist
uv build --wheel --out-dir dist
uv run --frozen python -I scripts/release.py verify-wheel dist/telegram_search_mcp-0.4.0-py3-none-any.whl
uv run --frozen python -I scripts/smoke-install-macos.py dist/telegram-search-mcp-macos-v0.4.0.zip
# Optional, with Homebrew TDLib installed; no login or database:
uv run --frozen python -I scripts/smoke-native-lifecycle.py
```

CI is configured for Linux/macOS and Python 3.12/3.14, followed by building and
performing a real isolated installation of the archive on macOS. Individual run
results are available under the repository's **Actions** tab, subject to access.

## Checks requiring user authorization or an installed client

- The account owner's new Telegram login for the 0.4 profile.
- Search and media retrieval through a live authorized account in the new version.
- Rendering inside an installed Gemini CLI. Gemini CLI was absent on the test Mac;
  its registration format and the standard MCP protocol were checked.
- Final verification of the new registration in personal Codex/Gemini clients after
  switching. The previous working Codex installation was preserved, so live
  Telegram search through its new registration has not been verified.
- Operation on a physical Intel Mac. Standard paths are supported, but no separate
  Intel device was available for testing.

The repeated profile-lock issue was addressed and tested with isolated concurrent
processes. The fix takes effect in a personal installation after signing in to the
new version and switching client registration. Existing active processes were
not stopped.
