# Security policy

Ferryman stores database credentials and moves data between databases, so a vulnerability in it can expose both. Please report one privately.

## Reporting a vulnerability

Report it through GitHub's private vulnerability reporting: on the repository's **Security** tab, choose **Report a vulnerability**, or open [a new report](https://github.com/ferryman-data/ferryman/security/advisories/new) directly. Only the maintainers can read it.

Do not open a public issue, pull request or discussion for a vulnerability, and do not include one in a bug report.

A useful report says:

- the version (the foot of the sidebar shows it) and how Ferryman is deployed;
- what an attacker needs to begin with: no account, a member's session, an API key and its permissions, or access to the network or the database;
- the steps to reproduce it, and what the attacker gains;
- a fix, if you have one in mind.

Never send real credentials or real data. A throwaway deployment from `docker-compose.yml` reproduces most things.

## What to expect

Ferryman has one maintainer, who reads every report and answers as soon as they can. No reply time is promised.

- A report accepted as a vulnerability is fixed in a new release, and the reporter is credited in the advisory unless they ask not to be.
- A GitHub security advisory is published once a fixed release exists.

Please give a fix a reasonable time to ship before you publish the details.

## Supported versions

Only the newest release gets security fixes. Ferryman is pre-1.0 and releases often: a fix ships as a new release, never as a patch to an older one. The [releases page](https://github.com/ferryman-data/ferryman/releases) names the newest.

## What counts

In scope: the code in this repository and the four published images (`ghcr.io/ferryman-data/ferryman-api`, `-worker`, `-scheduler` and `-web`) and the Helm chart (`ghcr.io/ferryman-data/charts/ferryman`). For example:

- using a connection your teams may not use;
- doing what your role or API key has no permission for;
- a stored secret returned, logged or sent in an alert;
- signing in as someone else, through a password or single sign-on;
- a pipeline or connection setting that runs code or reads files on the worker or the API.

Out of scope:

- the development stack (`docker-compose.yml`): its credentials are public on purpose. Ferryman refuses to start on its encryption key or session secret anywhere else, but nothing refuses its database and user passwords, so never reuse them;
- a deployment's own configuration, such as a weak secret, a published database port or a missing TLS proxy. The guide's [Deployment](docs/site/deployment.md) page says how to set those;
- what an Admin can do to their own organization, or what a database user Ferryman was given can do in that database;
- a vulnerability in a dependency or a base image that Ferryman's use of it doesn't reach. Report those upstream. An ordinary issue is welcome when a release should move to a fixed version.
