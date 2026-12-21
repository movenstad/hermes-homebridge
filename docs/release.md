# Making the repository public

The repository keeps its history when it goes public. There is no fresh history and no
replacement repository. The early history holds some values from a real install, so the
review below runs before the visibility change, and the owner decides what may stay.

Agents may run the review and report what they find. Only the owner changes the visibility,
and only the owner deletes or rewrites anything on GitHub. Agents never force-push for this.

## What blocks publication

Any real credential found anywhere below blocks the release. That means a password, token, API
key, private key, HAP setup code, or any other value that grants access. Rotate it first (change the
password, revoke the token). Then remove it from every GitHub place where that is possible.
Deleting a file does not revoke the credential, so rotate it even after removing it.

Setup metadata that grants no access (a LAN IP, a bridge name, room or accessory names) may
stay only when the owner explicitly accepts it after the review. Record the acceptance in the
release PR by type and location, never with the values.

## What a rewrite does not fix

Removing a value from history does not erase it. GitHub keeps pull-request refs
(`refs/pull/*`), cached views and forks, and anyone who cloned the repo keeps a copy. Never
write that old data is gone. Only say what was rotated and what was accepted.

## Checklist

Steps 1, 3 and 4 work in a mirror clone outside the repo, so every ref is included,
pull-request refs too. A mirror has no working tree. Steps 2, 6 and 7 need a normal clone.

```bash
git clone --mirror https://github.com/movenstad/hermes-homebridge.git ~/release-scan/hb.git
git -C ~/release-scan/hb.git for-each-ref --format='%(refname)'
```

1. **History and refs.** Search every blob and commit message reachable from any ref for
   - private keys, tokens and `password`/`token`/`secret` assignments
   - private IPv4 addresses, MAC addresses, `.local` and other LAN host names, e-mail
     addresses, home directory paths
   - the real install's own values, such as its IP, host and bridge names, room and
     accessory names and people's names. Pass these in on the command line. Never write
     them to a file in the repo.

   `git grep -n -E '<pattern>' $(git rev-list --all)` searches every file in every commit.
   `git log --all -G'<pattern>'` shows which commits add or remove a match, and
   `git log --all --grep='<pattern>'` searches commit messages.
   `git for-each-ref --contains <commit>` shows which refs reach a commit. A scanner only
   finds the patterns it knows, so also read the diff of every commit that replaced real
   values.
2. **Allowed matches.** These are expected and fine. The made-up examples in AGENTS.md and
   other made-up MACs in the tests, the default `homebridge.local` address, the fake's test
   password in `tests/fake_homebridge.py`, logins on `127.0.0.1` in tests, and the key in
   `tests/tls/`. Check that the certificate there is still for `localhost` only and that the
   key belongs to it. The two hashes must match.

   ```bash
   openssl x509 -in tests/tls/cert.pem -noout -subject -ext subjectAltName
   openssl pkey -in tests/tls/key.pem -pubout | sha256sum
   openssl x509 -in tests/tls/cert.pem -pubkey -noout | sha256sum
   ```
3. **Branches and tags.** List them on GitHub and locally. Every branch and tag on GitHub
   goes public along with `main`.
4. **Issues and pull requests.** Open and closed, all of them. `gh issue list` and
   `gh pr list` stop at 30 and print no text, so use `--state all --limit 1000 --json
   number,title,body,comments`. Then fetch the review comments
   (`gh api --paginate repos/<repo>/pulls/comments`), the review bodies
   (`gh api repos/<repo>/pulls/<n>/reviews`) and the edit history of every body and comment
   (GraphQL `userContentEdits`). Old revisions stay readable after an edit. The owner can
   delete a single revision on GitHub.
5. **Releases and metadata.** Release notes, the description, topics, homepage, wiki,
   Projects, Actions artifacts, environments, deployments, and the log of every Actions run
   (`gh run view <id> --log`). Check Actions secrets in the repository settings. A
   fine-grained token often cannot list them.
6. **Current tree.** Only the made-up examples from AGENTS.md. Run the same scan on `HEAD`.
7. **Clean clone.** From a fresh clone of the exact commit that goes public, run the pytest
   matrix (Python 3.11 to 3.14), `hermes plugins validate --install-deps .` and
   `hermes plugins doctor . --ci` with a current Hermes. AGENTS.md says how to get a hermes
   CLI.
8. **Record.** In the release PR, write what was reviewed, what was found (type and location
   only), what was rotated, and what metadata the owner accepted.
9. **Owner.** The owner changes the visibility. After that, check that an anonymous
   `git clone` works.
