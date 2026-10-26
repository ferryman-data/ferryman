# Signing in to Postgres with a cloud credential

A Postgres connection can sign in with one of the organisation's cloud credentials instead of a
password: for each connection it opens, DataRoute asks the cloud for a token and sends it as the
password. Set the credential up once under **Organisation**, then pick **Sign in with: Cloud
credential** on the connection.

Both clouds need:

- **SSL mode** `require`, `verify-ca` or `verify-full`: the token is the password.
- **User**: the database role the cloud identity signs in as (below).
- The API and the workers can reach the cloud's sign-in host: `login.microsoftonline.com` for
  Azure; for AWS, STS only when the credential assumes a role (an RDS token is signed without
  calling AWS).

## Azure Database for PostgreSQL (flexible server)

1. **App registration.** In Microsoft Entra ID, register an app (or reuse one) and add a client
   secret. Note the directory (tenant) ID, the application (client) ID, the secret and the app's
   display name.
2. **Cloud credential.** Under **Organisation → New cloud credential**, choose Microsoft Azure and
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
   CREATE USER dataroute;
   GRANT rds_iam TO dataroute;
   ```

   Then grant it what the connection needs, as for any role.
3. **IAM permission.** Give the IAM user (or the role the credential assumes) `rds-db:connect` on
   `arn:aws:rds-db:<region>:<account>:dbuser:<DbiResourceId or cluster resource id>/dataroute`.
4. **Cloud credential.** Under **Organisation → New cloud credential**, choose Amazon Web Services
   with the access key ID and secret, a region, and the role ARN if it should assume one. **Test
   sign-in** should answer with the ARN.
5. **Connection.** Host the instance or cluster endpoint (`….<region>.rds.amazonaws.com`; the token
   is signed for that region, and for any other host name in the credential's region), the port,
   the database, SSL mode `require`, **User** `dataroute`, **Sign in with: Cloud credential** and
   the credential.

## Checking it end to end

DataRoute's tests replace both clouds with stand-ins, so before relying on this, check it against
your own accounts:

1. **Test sign-in** on the credential answers as above.
2. **Test** on the connection says connected. That is a real token sent to the real server.
3. A pipeline from (or to) the connection runs to **Succeeded**.
4. **Wrong user:** change User to a name with no role. Test fails with the server's refusal
   (for RDS, `PAM authentication failed for user …`).
5. **Unencrypted:** set SSL mode to `prefer` and save. Saving is refused: "A cloud sign-in sends a
   token as the password, so the connection must be encrypted…".
6. **Azure host:** set an Azure connection's host to anything outside
   `.postgres.database.azure.com`. Saving is refused.
7. **In use:** delete the credential while the connection uses it. It is refused with the
   connection's name.
8. **Revoked secret:** delete the client secret in Entra (or deactivate the access key). The next
   run fails, as Failed, not a configuration error, and is retried. On Azure the reason is Entra's
   (`AADSTS7000215: Invalid client secret provided.`); on AWS the token is signed without calling
   AWS, so the database's refusal is the reason (or STS's, when the credential assumes a role).
   Enter a new secret on the credential and the next run succeeds, with no change to the
   connection.
