# Identify people with the HA login and reach them through a web app

## Context and Problem Statement

People reach an agent through the management UI, and an agent reaches a
person through a notification of HA. The UI has no login. The app admits each
request from an allowed address, and it does not know who sent it. So an agent
cannot tell two people apart, and it cannot address one of them. The UI is not
an installed app on a phone, and a notice opens in the HA Companion app.

People must be able to talk to agents directly from a phone. An agent must
know who speaks, and must be able to reach one person.

Two facts limit the choice. All people of an installation are operators. No
person connects from outside the private network without a VPN.

### Terms

| Term | Meaning |
|---|---|
| Person | An active user of HA who signs in to hagent. |
| PWA | Progressive web app: a web page that a phone installs and opens like an app. |
| Web Push | The web standard that sends a notification to an installed web app or a browser through the push service of its vendor. |
| PKCE | A check that ties a login code to the browser that asked for it. |

## Decision

Use HA as the identity provider, and make the management UI a PWA.

- **Login.** The app uses the OAuth 2 flow of HA with PKCE and `state`. HA
  needs no registration of the client. The app reads the user from HA once,
  then revokes the HA token. It keeps no HA token of a person.
- **Session.** The app keeps its own session in a cookie with the prefix
  `__Host-` and the attributes `HttpOnly`, `Secure` and `SameSite=Lax`. A
  browser sends a cookie to each port of a host, so the forward to a machine
  must continue to drop cookies. The Origin check stays.
- **One role.** Each person has all rights of the operator. There are no
  roles, no private chats and no access lists for people. The app records the
  person on each message, answer and change, so a later decision can add rights.
- **The address list stays.** Login adds identity. It does not make hagent safe
  on the public internet.
- **HA outage.** A session continues while HA is down. A new login needs HA. An
  option in the options file turns the login off, so the administrator of the
  host can always get in. An install without HTTPS uses this option too.
- **End of access.** The app compares its sessions with the user list of HA. It
  ends the sessions of a user that HA removed or turned off.
- **One UI.** The PWA is the management UI with a phone layout, not a second
  program.
- **Notices.** A person turns on Web Push on each device. An agent can address
  a notice to one person or to all. The notice opens the message in the PWA.
- **HA notifications stay for critical notices.** Web Push has no documented
  level that passes the silent mode of a phone. The HA Companion app has one. A
  person with no Web Push device also gets notices through HA, as now.

Accepted costs:

- The PWA and Web Push need HTTPS. The install guide must give a way to get it.
- On iOS, a person must add the app to the Home Screen before Web Push works.
- The app sends each notice to the push service of Apple, Google or Mozilla.
  Web Push encrypts the content. The service sees the time and the device.
- The command that reads the user (`auth/current_user`) is not in the public
  WebSocket documentation of HA. An HA release can change it.

## Alternatives Considered

- **Accounts of hagent.** They work with no HA. But each person gets one more
  password, and hagent must store and reset it.
- **The identity of the VPN or of a proxy.** It needs no login page. But it
  ties hagent to one network product, and it does not give the HA user that
  notifications and `person` entities use.
- **A separate OpenID Connect provider.** It is a full standard. But the user
  must run one more service, and HA already knows each person.
- **Roles from the start.** They would let guests use one agent. But each route
  then needs a rights check, and no person needs it now.
- **A native app.** It can send critical notices. But it needs two platforms, a
  store release and its own code.
- **A chat inside the HA frontend.** It has the login already. But it binds the
  UI to the frontend of HA, and ADR 2026-12-08 moved hagent out of HA.

## More Information

- HA authentication API:
  https://contributors.home-assistant.io/core/internals/auth-api/
- Web Push on iOS:
  https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/
- Revisit when a person must not have the rights of the operator, or when
  hagent must be open to the internet.
