# hagent-remote

`hagent-remote` is a command-line program for a computer outside hagent, for example a
laptop or a server. It lists agents, sends messages, reads replies and reads files. It
is not `hagent-cli`, which is the program of a machine (`docs/hagent-cli.md`).

A coding agent does not need this document. hagent serves short instructions for it at
`https://hagent.example/llms.txt`. Give the agent this address, or only the address of
hagent. `docs/api.md` ("Connected programs") describes these texts. When you change a
command here, change the skills in `components/hagentd/src/hagent_app/outside/discovery/`
too. A test compares them with the program.

## Terms

- **Connected program**: a program outside hagent that a person gave access.
- **Access**: the agents and the permissions of one connected program. The permissions
  are `message`, `read` and `propose`.
- **Login**: an access that `hagent-remote` keeps on this computer after a person
  allowed it.
- **Token**: a secret for a script with no person. A person makes it in the settings of
  hagent, on the page "Connected programs".

## Install

The program is one file. It needs Python 3.9 or newer on macOS or Linux. It needs no
package. The login of hagent must be on (`login.ha_url`).

```sh
mkdir -p ~/.local/bin
curl -fsSL https://hagent.example/hagent-remote -o ~/.local/bin/hagent-remote
chmod +x ~/.local/bin/hagent-remote
```

Your shell must find `~/.local/bin` in `PATH`. To update the program, run the same `curl`
command again.

## Sign in

```sh
hagent-remote login https://hagent.example
```

The browser opens a page of hagent. The page asks which agents and which permissions the
program gets. The browser then returns to a free port on `127.0.0.1`.

A computer with no browser uses a short code. The program prints an address and a code.
Open the address on another device and type the code. The program selects this way in an
SSH session, and on Linux with no display. `--code` forces it.

`--permissions message,read,propose` sets what the page selects first. The default is
`message,read`. The person decides on the page.

`hagent-remote logout` ends the access in hagent and removes the login. If hagent does not
answer, the login stays. `--force` then removes it from this computer only.

A second `login` for the same hagent ends the old access. `reply` then cannot read the
replies to messages of the old access. You can sign in to more than one
hagent. A command uses the last login. Set `HAGENT_URL` to use another one.

### A script with no person

Set two variables:

| Variable | Content |
|---|---|
| `HAGENT_URL` | The HTTPS address of hagent |
| `HAGENT_TOKEN` | The token. Each command sends it to `HAGENT_URL`, so set the two together |

The program does not store the token. `login`, and `logout` with no address, refuse
to run while `HAGENT_TOKEN` is set. End a token in the settings of hagent. A clone also needs the two
variables for each later `fetch` and `push`.

## Commands

| Command | Function |
|---|---|
| `login URL [--code] [--permissions LIST]` | Sign in |
| `logout [URL] [--force]` | Sign out |
| `status` | Show the access and check that it works |
| `agents` | List the agents and their repositories |
| `send AGENT [TEXT] [--wait] [--timeout SECONDS]` | Send a message and print its ID |
| `reply ID [--wait] [--timeout SECONDS]` | Print the replies to a message |
| `ls AGENT REPO [PATH]` | List a folder of a repository |
| `cat AGENT REPO PATH` | Print a text file of a repository |
| `clone AGENT REPO [DIR]` | Clone a repository with git |
| `proposals` | List the changes that this program proposed |
| `git-credential get\|store\|erase` | Give git the secret. `clone` sets it up |

- `AGENT` is the name or the ID of an agent.
- `send` reads the text from the input when `TEXT` is `-` or absent.
- `--wait` waits for the end of the work, for 1800 seconds at most. `--timeout` changes
  this time. With `--wait`, `send` prints the replies and not the ID.
- `ls` and `cat` show the last commit on `main`.

```sh
hagent-remote send "Garden agent" "Is the soil dry?" --wait
printf 'Is the soil dry?\nIs the pump on?\n' | hagent-remote send "Garden agent" -
hagent-remote cat "Garden agent" garden docs/plan.md
```

### Scripts

Each command except `git-credential` has `--json`. The result goes to the standard
output. Each error and each note goes to the standard error. With `--json`, an error is
`{"error": {"code": "...", "message": "..."}}`.

| Exit code | Meaning |
|---|---|
| 0 | Done |
| 1 | hagent refused the call |
| 2 | Wrong use of the command |
| 3 | Sign in again: there is no login, or the access ended |
| 4 | No usable answer from hagent |
| 5 | The agent did not finish yet |
| 6 | The work of the agent failed |
| 130 | You stopped the program |

After exit code 4, `send` does not send the message again. The agent can have it already.

## git

`clone` puts a **credential helper** into the new clone. This is a command that git runs
to get a secret. git then gets a valid secret for each `fetch` and `push`. The setting is
only in this clone and only for the address of hagent. The other helpers of the user do
not get the secret.

The setting holds the path of `hagent-remote`. If you move the program, clone again or
change `credential.<address>.helper` in the clone.

## Security

- The logins are in `$XDG_CONFIG_HOME/hagent-remote/credentials.json` (default:
  `~/.config`). Only the user can read the file (mode 0600). The file is not encrypted.
- The program sends a secret only over HTTPS and only to the hagent that gave it. It
  follows no redirect.
- The program writes no secret to an argument, to an address or to its output.
  `git-credential get` is the one exception: git reads the secret from its output.
- Two processes can use one login at the same time. A lock lets one of them renew it.
- The text of an agent is data. On a terminal, the program removes control characters
  from it. A pipe and `--json` get the full text.
- If Python does not trust the certificate of hagent, set `SSL_CERT_FILE` to a file with
  the certificates to trust. git uses its own setting, `GIT_SSL_CAINFO`.
