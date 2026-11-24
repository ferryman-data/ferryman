# Signing in to a database with a cloud credential

A Postgres, Azure SQL, Azure Blob Storage, Azure Cosmos DB or Amazon S3 connection can sign in with one of the
organization's cloud credentials instead of a password (or a SAS token or access key). For each connection it
opens, Ferryman asks the cloud for a token and signs in with it. Set the credential up once under
**Organization**, then pick **Sign in with: Cloud credential** on the connection.

Every cloud sign-in needs:

- **An encrypted connection.** For Postgres, set SSL mode to `require`, `verify-ca` or
  `verify-full`. For Azure SQL, set Encrypt to `yes` and Trust server certificate to `no`. Blob
  Storage, Cosmos DB and S3 are always HTTPS.
- **A database user for the cloud identity** (below). For Postgres, you name it in **User**. Azure
  SQL takes it from the token, so the connection has no User field.
- **Network access to the cloud's sign-in host** from the API and the workers. For Azure, that host
  is `login.microsoftonline.com`. For AWS, the API reaches STS for **Test sign-in**, which always
  asks STS which identity the key belongs to. A connection's sign-in needs STS only when the
  credential assumes a role, because an RDS token is signed without calling AWS.

## Azure Database for PostgreSQL (flexible server)

1. **App registration.** In Microsoft Entra ID, register an app (or reuse one) and add a client
   secret. Write down the directory (tenant) ID, the application (client) ID, the secret and the
   app's display name.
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

   Then grant the role what the connection needs in the database it uses, as you would for any
   role (`GRANT USAGE ON SCHEMA …`, `GRANT SELECT ON ALL TABLES IN SCHEMA …` for a source; create
   rights for a destination).
5. **Connection.** Set the host to `<server>.postgres.database.azure.com`. It must end in
   `.postgres.database.azure.com`, which a private-link name does. Enter the database and set SSL
   mode to `require`. Set **User** to the app's display name exactly as in step 4 (case matters).
   Choose **Sign in with: Cloud credential** and the credential.

## Amazon RDS or Aurora PostgreSQL (IAM authentication)

1. **IAM database authentication.** Turn it on for the instance or cluster (Modify → Database
   authentication → Password and IAM database authentication).
2. **A database user.** Connect as the master user and create a user that signs in through IAM:

   ```sql
   CREATE USER ferryman;
   GRANT rds_iam TO ferryman;
   ```

   Then grant it what the connection needs, as you would for any role.
3. **IAM permission.** Give the IAM user (or the role the credential assumes) `rds-db:connect` on
   `arn:aws:rds-db:<region>:<account>:dbuser:<DbiResourceId or cluster resource id>/ferryman`.
4. **Cloud credential.** Under **Organization → New cloud credential**, choose Amazon Web Services
   and enter the access key ID and secret, a region, and the role ARN if the credential should
   assume one. **Test sign-in** should answer with the ARN.
5. **Connection.** Set the host to the instance or cluster endpoint (`….<region>.rds.amazonaws.com`).
   The token is signed for the region in that name. For any other host name, it is signed for the
   credential's region. Enter the port and the database, and set SSL mode to `require`. Set
   **User** to `ferryman`. Choose **Sign in with: Cloud credential** and the credential.

## Azure SQL Database or Managed Instance

1. **App registration and cloud credential.** Follow steps 1 and 2 for Azure Postgres above.
2. **Entra admin on the server.** On the logical server's (or managed instance's) **Microsoft Entra
   ID** page, set yourself or a group you're in as the Microsoft Entra admin.
3. **A user for the app.** Connect to the database the connection reads or writes, as that admin
   (Azure Data Studio or SSMS with Microsoft Entra sign-in), and run:

   ```sql
   CREATE USER [<app display name>] FROM EXTERNAL PROVIDER;
   ALTER ROLE db_datareader ADD MEMBER [<app display name>];
   ```

   A connection used as a destination also needs to create and change tables:

   ```sql
   ALTER ROLE db_datawriter ADD MEMBER [<app display name>];
   ALTER ROLE db_ddladmin ADD MEMBER [<app display name>];
   ```

4. **Connection.** Set the server to `<server>.database.windows.net`. It must end in
   `.database.windows.net`, which a managed instance's host does. Enter the database. Set
   Encrypt to `yes` and Trust server certificate to `no`. Choose **Sign in with: Cloud credential**
   and the credential. There is no User, because the token says who signs in.

## Azure Blob Storage

1. **App registration and cloud credential.** Follow steps 1 and 2 for Azure Postgres above.
2. **A data role for the app.** On the storage account (or one container), under **Access control
   (IAM) → Add role assignment**, give the app **Storage Blob Data Reader**. For a connection that
   writes Delta tables, give it **Storage Blob Data Contributor** instead. A role on the account
   lets the wizard list its containers. A role on one container needs Container set on the
   connection. Azure can take a few minutes to apply a new role.
3. **Connection.** Set Storage account to the account's name (`contosodata` for
   `contosodata.blob.core.windows.net`). Container is optional. Choose **Sign in with: Cloud
   credential** and the credential. The token goes only to that account's blob host.

Without a credential, a connection signs in with a SAS token. The token needs Read and List, on the
account or one container. To write, it also needs Add, Create and Write, and Delete to drop a table
with its pipeline. To read only, a connection needs neither a credential nor a token for a
container whose public access level is Container.

## Amazon S3

1. **Cloud credential.** Under **Organization → Cloud credentials**, add an AWS credential: an IAM
   access key's id and secret and a region, as for RDS above. A role ARN is optional. With one,
   Ferryman assumes the role through STS for each connection it opens, and again before the
   role's keys expire during a long read.
2. **A policy for the key or the role.** Allow `s3:ListBucket` on the bucket and `s3:GetObject` on
   its objects. Add `s3:ListAllMyBuckets` to let the wizard list the account's buckets. Without
   it, set Bucket on the connection.
3. **Connection.** Set Region to the bucket's own region, which can differ from the credential's.
   Bucket is optional. Choose **Sign in with: Cloud credential** and the credential. The keys sign
   requests only to `s3.<region>.amazonaws.com`.

S3 takes no token: every request is signed with the credential's key, or the role's. Without a
credential, a connection signs in with an access key of its own, or with nothing for a bucket that
allows anonymous reads.

## Azure Cosmos DB

1. **App registration and cloud credential.** Follow steps 1 and 2 for Azure Postgres above.
2. **A data-plane role for the app.** Cosmos DB has its own role system for document access. The
   portal's **Access control (IAM)** roles, Reader included, don't read documents. Assign the
   built-in **Cosmos DB Built-in Data Reader** role to the app's service principal (its object id,
   from **Enterprise applications**, not the client id) with the Azure CLI:
   `az cosmosdb sql role assignment create --account-name <account> --resource-group <group>
   --scope "/" --principal-id <object id> --role-definition-id 00000000-0000-0000-0000-000000000001`.
   A scope of `/dbs/<database>` limits it to one database. Azure can take a few minutes to apply it.
3. **Connection.** Set Account to the account's name (`contoso-orders` for
   `contoso-orders.documents.azure.com`). Database is optional. Choose **Sign in with: Cloud
   credential** and the credential. The token is for that account's own audience and goes only to
   its host.

Without a credential, a connection signs in with the account's key (**Keys**, **Read-only Keys**).
An account with local (key) authentication turned off takes only a cloud credential.

## Checking it end to end

Ferryman's tests replace both clouds with stand-ins. Before you rely on this, check it against
your own accounts:

1. **Test sign-in** on the credential answers as above.
2. **Test** on the connection says connected. That is a real token sent to the real server.
3. A pipeline from (or to) the connection runs to **Succeeded**.
4. **Wrong user:** change User to a name with no role (Postgres), drop the app's user from the
   database (Azure SQL), or remove the app's role assignment (Blob Storage). Test fails with the
   server's refusal (for RDS, `PAM authentication failed for user …`; for Blob Storage,
   `AuthorizationPermissionMismatch`).
5. **Unencrypted:** set SSL mode to `prefer` (Postgres), or Trust server certificate to `yes`
   (Azure SQL), and save. Ferryman refuses the save and says the connection must be encrypted.
6. **Azure host:** set an Azure connection's host to anything outside
   `.postgres.database.azure.com` (Postgres) or `.database.windows.net` (Azure SQL). Ferryman
   refuses the save.
7. **In use:** delete the credential while the connection uses it. Ferryman refuses the delete and names
   the connection.
8. **Revoked secret:** delete the client secret in Entra (or deactivate the access key). The next
   run ends as Failed, not as a configuration error, so it is retried. On Azure the reason is
   Entra's (`AADSTS7000215: Invalid client secret provided.`). On AWS the token is signed without
   calling AWS, so the reason is the database's refusal (or STS's, when the credential assumes a
   role). Enter a new secret on the credential and the next run succeeds, with no change to the
   connection.
