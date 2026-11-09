# Signing in to a database with a cloud credential

A Postgres, Azure SQL, Azure Blob Storage or Azure Cosmos DB connection can sign in with one of the organization's
cloud credentials instead of a password (or SAS token): for each connection it opens, Ferryman asks the cloud for a token and
signs in with it. Set the credential up once under **Organization**, then pick **Sign in with:
Cloud credential** on the connection.

Every cloud sign-in needs:

- **An encrypted connection.** Postgres: SSL mode `require`, `verify-ca` or `verify-full`. Azure
  SQL: Encrypt `yes` and Trust server certificate `no`. Blob Storage and Cosmos DB are always HTTPS.
- **A database user for the cloud identity** (below). Postgres names it in **User**; Azure SQL
  takes it from the token, so its User field goes away.
- The API and the workers can reach the cloud's sign-in host: `login.microsoftonline.com` for
  Azure. For AWS, the API reaches STS for **Test sign-in**, which always asks it who the key is;
  a connection's sign-in needs STS only when the credential assumes a role (an RDS token is
  signed without calling AWS).

## Azure Database for PostgreSQL (flexible server)

1. **App registration.** In Microsoft Entra ID, register an app (or reuse one) and add a client
   secret. Note the directory (tenant) ID, the application (client) ID, the secret and the app's
   display name.
2. **Cloud credential.** Under **Organization → New cloud credential**, choose Microsoft Azure and
   enter the directory ID, client ID and secret. **Test sign-in** should answer "signed in as App
   … in directory …".
3. **Entra on the server.** On the server's **Authentication** page, allow Microsoft Entra
   authentication and add yourself (or a group you're in) as a Microsoft Entra administrator.
4. **A role for the app.** Connect to the `postgres` database as that administrator, with a token
   as the password, and create the app's role:

   ```bash
   export PGPASSWORD=$(az account get-access-token --resource-type oss-rdbms --query accessToken -o tsv)
   psql "host=<server>.postgres.database.azure.com dbname=postgres user=<your UPN> sslmode=require" \
     -c "select * from pgaadauth_create_principal('<app display name>', false, false);"
   ```

   Then grant it what the connection needs in the database it uses, as for any role (`GRANT
   USAGE ON SCHEMA …`, `GRANT SELECT ON ALL TABLES IN SCHEMA …` for a source; create rights for
   a destination).
5. **Connection.** Host `<server>.postgres.database.azure.com` (it must end in
   `.postgres.database.azure.com`; a private-link name does), the database, SSL mode `require`,
   **User** the app's display name exactly as in step 4 (case matters), **Sign in with: Cloud
   credential** and the credential.

## Amazon RDS or Aurora PostgreSQL (IAM authentication)

1. **IAM database authentication.** Turn it on for the instance or cluster (Modify → Database
   authentication → Password and IAM database authentication).
2. **A database user.** Connect as the master user and create one that signs in through IAM:

   ```sql
   CREATE USER ferryman;
   GRANT rds_iam TO ferryman;
   ```

   Then grant it what the connection needs, as for any role.
3. **IAM permission.** Give the IAM user (or the role the credential assumes) `rds-db:connect` on
   `arn:aws:rds-db:<region>:<account>:dbuser:<DbiResourceId or cluster resource id>/ferryman`.
4. **Cloud credential.** Under **Organization → New cloud credential**, choose Amazon Web Services
   with the access key ID and secret, a region, and the role ARN if it should assume one. **Test
   sign-in** should answer with the ARN.
5. **Connection.** Host the instance or cluster endpoint (`….<region>.rds.amazonaws.com`; the token
   is signed for that region, and for any other host name in the credential's region), the port,
   the database, SSL mode `require`, **User** `ferryman`, **Sign in with: Cloud credential** and
   the credential.

## Azure SQL Database or Managed Instance

1. **App registration and cloud credential**, as steps 1 and 2 for Azure Postgres above.
2. **Entra admin on the server.** On the logical server's (or managed instance's) **Microsoft Entra
   ID** page, set yourself or a group you're in as the Microsoft Entra admin.
3. **A user for the app.** Connect to the database the connection reads or writes, as that admin (Azure Data
   Studio or SSMS with Microsoft Entra sign-in), and run:

   ```sql
   CREATE USER [<app display name>] FROM EXTERNAL PROVIDER;
   ALTER ROLE db_datareader ADD MEMBER [<app display name>];
   ```

   A connection used as a destination also needs to create and change tables:

   ```sql
   ALTER ROLE db_datawriter ADD MEMBER [<app display name>];
   ALTER ROLE db_ddladmin ADD MEMBER [<app display name>];
   ```

4. **Connection.** Server `<server>.database.windows.net` (it must end in `.database.windows.net`;
   a managed instance's host does), the database, Encrypt `yes`, Trust server certificate `no`,
   **Sign in with: Cloud credential** and the credential. There is no User: the token says who
   signs in.

## Azure Blob Storage

1. **App registration and cloud credential**, as steps 1 and 2 for Azure Postgres above.
2. **A data role for the app.** On the storage account (or one container), under **Access control
   (IAM) → Add role assignment**, give the app **Storage Blob Data Reader**, or **Storage Blob Data
   Contributor** for a connection that writes Delta tables. A role on the account
   lets the wizard list its containers; a role on one container needs Container set on the
   connection. Azure can take a few minutes to apply a new role.
3. **Connection.** Storage account the account's name (`contosodata` for
   `contosodata.blob.core.windows.net`), Container optional, **Sign in with: Cloud credential** and
   the credential. The token goes only to that account's blob host.

Without a credential, a connection signs in with a SAS token (Read and List, on the account or one
container; to write, also Add, Create and Write, and Delete to drop a table with its pipeline), or,
to read only, with neither for a container whose public access level is Container.

## Azure Cosmos DB

1. **App registration and cloud credential**, as steps 1 and 2 for Azure Postgres above.
2. **A data-plane role for the app.** Cosmos DB's document access is its own role system: the
   portal's **Access control (IAM)** roles, Reader included, don't read documents. Assign the
   built-in **Cosmos DB Built-in Data Reader** role to the app's service principal (its object id,
   from **Enterprise applications**, not the client id) with the Azure CLI:
   `az cosmosdb sql role assignment create --account-name <account> --resource-group <group>
   --scope "/" --principal-id <object id> --role-definition-id 00000000-0000-0000-0000-000000000001`.
   A scope of `/dbs/<database>` limits it to one database. Azure can take a few minutes to apply it.
3. **Connection.** Account the account's name (`contoso-orders` for
   `contoso-orders.documents.azure.com`), Database optional, **Sign in with: Cloud credential** and
   the credential. The token is for that account's own audience and goes only to its host.

Without a credential, a connection signs in with the account's key (**Keys**, **Read-only Keys**).
An account with local (key) authentication turned off takes only a cloud credential.

## Checking it end to end

Ferryman's tests replace both clouds with stand-ins, so before relying on this, check it against
your own accounts:

1. **Test sign-in** on the credential answers as above.
2. **Test** on the connection says connected. That is a real token sent to the real server.
3. A pipeline from (or to) the connection runs to **Succeeded**.
4. **Wrong user:** change User to a name with no role (Postgres), drop the app's user from the
   database (Azure SQL), or remove the app's role assignment (Blob Storage). Test fails with the
   server's refusal (for RDS, `PAM authentication failed for user …`; for Blob Storage,
   `AuthorizationPermissionMismatch`).
5. **Unencrypted:** set SSL mode to `prefer` (Postgres), or Trust server certificate to `yes`
   (Azure SQL), and save. Saving is refused, saying the connection must be encrypted.
6. **Azure host:** set an Azure connection's host to anything outside
   `.postgres.database.azure.com` (Postgres) or `.database.windows.net` (Azure SQL). Saving is
   refused.
7. **In use:** delete the credential while the connection uses it. It is refused with the
   connection's name.
8. **Revoked secret:** delete the client secret in Entra (or deactivate the access key). The next
   run fails, as Failed, not a configuration error, and is retried. On Azure the reason is Entra's
   (`AADSTS7000215: Invalid client secret provided.`); on AWS the token is signed without calling
   AWS, so the database's refusal is the reason (or STS's, when the credential assumes a role).
   Enter a new secret on the credential and the next run succeeds, with no change to the
   connection.
