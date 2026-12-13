# Reading a password from a secret store

A connection's secret (a password, a key, a token) can stay in your own vault instead of in Ferryman. You add
the vault once under **Organization** as a **secret store**, and on a connection you choose **From a secret
store** and name the secret. Ferryman then reads that secret from the vault each time it opens the connection,
whether for a run, a test or a table list. It never keeps what it read, and it never writes to the vault.

Azure Key Vault is the one kind of store.

What this gives you:

- **Rotation without touching Ferryman.** Change the secret's value in the vault, and the next connection uses
  it. Ferryman reads the secret's current version every time.
- **No copy to guard.** Ferryman's database holds the store's name and the secret's name, never the value.
- **Nothing stored at all, with the host's identity.** A store can sign in to the vault as the machine
  Ferryman runs on, so Ferryman holds no credential for the vault either.

Only a connection's secrets can be read from a store. A cloud credential's client secret and an alert
channel's webhook address are entered in Ferryman and stored there, encrypted.

## Add a secret store

Under **Organization → New secret store**:

- **Key vault name** is the first part of the vault's address: `prod-vault` for
  `https://prod-vault.vault.azure.net`. Ferryman reaches only that host, over HTTPS.
- **Sign in to the vault with** the host's own identity or a cloud credential (both below).
- **Secrets it gives out** lists what connections may read, one per line. Each line is a secret's name
  (`warehouse-password`), or the start of a name ending in `*` (`db-*`). `*` alone is every secret. A
  connection can read only these, whatever else the sign-in could read. A new store gives out none.
- **Who can have a connection read its secrets** works as it does for a cloud credential. A new store is for
  admins only. An admin can open it to chosen [teams](./using.md#teams), or to everyone who can edit
  connections.

The identity that signs in needs to read secret values in the vault, and nothing more. When the vault uses
Azure role-based access control, that is the **Key Vault Secrets User** role on the vault. Give the identity
that role on the one vault, not on a subscription.

**Test sign-in**, on the store's row, signs in from the API right away. Name a secret in the dialog and it
reads that secret as proof, without showing its value.

Managing stores needs the `secret_stores` permissions (Admin only by default). An API key can never hold
them.

### With the host's own identity

Ferryman asks Azure for a token as the identity of the machine it runs on. Both the API and the workers read
secrets (the API for a connection's test and its table list, the workers for runs), so both need the identity.
Ferryman chooses how to ask from what the platform sets in the process's environment:

| Where Ferryman runs | What gives it an identity |
| --- | --- |
| Azure Kubernetes Service | [Microsoft Entra Workload ID](https://learn.microsoft.com/azure/aks/workload-identity-overview): a service account annotated with the identity's client ID, and the label `azure.workload.identity/use: "true"` on the pods. The Helm chart takes both as [`identity`](./deployment.md#kubernetes-with-helm). |
| Azure App Service or Container Apps | A managed identity assigned to the app. |
| An Azure virtual machine | A managed identity assigned to the machine. Ferryman asks the instance metadata service at `169.254.169.254`. |

When the host has more than one identity, enter the client ID of the one to use in **Identity's client ID**.
Outside Azure there is no host identity, so use a cloud credential.

### With a cloud credential

Choose one of the organization's Azure [cloud credentials](./using.md#organization): a Microsoft Entra service
principal and its client secret, which Ferryman stores encrypted. You need the right to use the credential to
give it to a store, and to change the vault or the secret names of a store that has it. You can't delete
a credential that a store uses.

## Name a secret on a connection

Once a store exists that you may use, every secret on the connection form has a choice: **Entered here** or
**From a secret store**. Choose the store and enter the secret's name as it is in the vault. The form shows
the names the store gives out.

- Saving checks that the store gives out that name, and the check before a connection is saved reads the
  secret and connects with it.
- A connection keeps the secret it names when its other settings change. Nothing needs entering again,
  because Ferryman holds nothing to hand over.
- Switching a secret from **Entered here** to a store deletes the value Ferryman had stored.
- You need the right to use the store to name a secret in it, or to change any other setting of a connection
  that reads from it. Renaming the connection doesn't need it.
- A store that a connection reads from can't be deleted. The refusal names the connections.

[In files](./files.md), such a secret is written as the store's name and the secret's name:
`password: { store: Production vault, secret: warehouse-password }`. It needs no environment variable.

## When a read fails

- **If the vault can't be reached, refuses the sign-in or the read, or is throttling,** the run fails (Failed)
  and is retried, as when a database is unreachable. Fixing it in Azure is enough.
- **If the vault has no secret of that name, the secret is empty, the store no longer gives that
  name out, or the store was deleted,** the run ends as a configuration error. It is not retried until the
  connection or the store is put right.

The reason is on the run, with Key Vault's own error code. A secret's value is never in a run's error, a log
line, an alert or the audit log. The audit log records who added, changed or deleted a store, and which
fields changed.

## Limits

- Azure Key Vault only, in the public Azure cloud.
- The secret's current version is read. A connection can't pin a version.
- Nothing is cached. Every connection Ferryman opens reads its secrets again, so a vault that is down stops
  the runs that need it. A run opens a few connections, far below Key Vault's own request limits.
- A secret's value is used as it is in the vault. A value with a trailing line break is sent with it.
- Reading a secret from a real Key Vault, and each of the three host identities, were built from Microsoft's
  references and tested against stand-ins. They haven't been run against Azure.
