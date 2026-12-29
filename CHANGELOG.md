# Changelog

## [0.69.0](https://github.com/ferryman-data/ferryman/compare/v0.68.0...v0.69.0) (2026-12-29)


### ⚠ BREAKING CHANGES

* a pipeline into a SQL Server table whose key ignores case or accents now stops with a configuration error when two source rows have keys that differ only in that way. Give the key a collation that tells them apart, or correct the rows at the source.
* a CDC pipeline on a MySQL or MariaDB table that a foreign key changes with CASCADE or SET NULL now stops with a configuration error, unless the server is MySQL 9.6 or later. Read the table with FULL_LOAD, or make the foreign key RESTRICT. A pipeline with a FLOAT column needs a restart from the beginning to correct the values already copied.
* **scheduler:** Migration 0065 adds the column pipeline_runs.job_deleted. Run `alembic upgrade head` (the migrate step) when upgrading.
* a UUID column of a Parquet file arrived as text with quotation marks around it. Rows already copied keep them until they are read again. If such a column is a pipeline's key, empty the destination table and restart the pipeline from the beginning, or each row is kept twice.
* a folder whose files hold doubles in some and bigint or decimal values in others now types that column numeric, not double precision. A destination that can't hold every numeric (SQL Server, Delta, Snowflake) asks for that loss to be accepted before the next run writes. A full load that meets a number its column's type can't hold stops with a configuration error where it used to round.
* a PostgreSQL CDC pipeline now stops as a configuration error on a partitioned table or one other tables inherit from, on a primary key that is deferrable or that uses an index's INCLUDE columns unless the table has another replica identity that covers it, and on a virtual generated column it copies. Its runs succeeded before while changes were missing. Read such a table with FULL_LOAD or INCREMENTAL, or change the table as the message says.

### Bug fixes

* **alerts:** send a job's alerts in order, and none twice after a slow pass ([219ee24](https://github.com/ferryman-data/ferryman/commit/219ee2468c02a12150139905d96aa769be4b4b23))
* **api:** count no sign-in attempt that the database's outage ended ([da536b2](https://github.com/ferryman-data/ferryman/commit/da536b257467f820f7206483249bc3a84937d1d9))
* **api:** drop the slot of a pipeline deleted after it was switched off CDC ([1909d7e](https://github.com/ferryman-data/ferryman/commit/1909d7eb3f1fd28c5c03e91e95d2469939177772))
* **api:** give back only the sign-in attempt that the outage ended ([23945ca](https://github.com/ferryman-data/ferryman/commit/23945cabcc19cb7843e52caeaebba154eceee490))
* **api:** name a secret store's connections only to someone who may see connections ([9a93832](https://github.com/ferryman-data/ferryman/commit/9a938326c179db6de7444e10f1f23b581e8b8b90))
* **api:** never give a user a role as it is edited or deleted ([7321f50](https://github.com/ferryman-data/ferryman/commit/7321f507196470d5d12ffc00ff31b6d57a94cf4f))
* **api:** read a moved connection's old secrets after its lock is let go ([1f14d99](https://github.com/ferryman-data/ferryman/commit/1f14d99338fadc7e24add6584723dec5faba75d5))
* **api:** refuse a sign-on provider's malformed answer instead of failing ([42e61be](https://github.com/ferryman-data/ferryman/commit/42e61be27e8ffdf93da6d5e7ca540176a6bc6e1a))
* **api:** send the security headers with a 500, and refuse a cloud credential's taken name ([a8caf64](https://github.com/ferryman-data/ferryman/commit/a8caf648be1f83f0e3f2bba21c62db55dbcee64e))
* check the use of a connection when a key's addresses change and when it is deleted ([791fde1](https://github.com/ferryman-data/ferryman/commit/791fde18087a5a042183233980701cf080e88aaf))
* **cli:** finish an apply whose delete outlasts its request, and say how to replace an unmanaged pipeline ([6d73063](https://github.com/ferryman-data/ferryman/commit/6d730637ccb71aacd7e45039c71a36f9eb90adb6))
* **cli:** read only plain digits in a file as a number ([2d1ea9c](https://github.com/ferryman-data/ferryman/commit/2d1ea9cc446825250ad8bdbf9919d50be97e43bd))
* compare an incremental read's watermark with a real column as a real ([1d57d80](https://github.com/ferryman-data/ferryman/commit/1d57d8089abebb764ab61676e86c120d5fe784a7))
* copy MySQL rows whose changes the binary log doesn't show ([06cddde](https://github.com/ferryman-data/ferryman/commit/06cddde487048b237212a16fe38039da1962de59))
* count sign-in attempts by IPv6 network, and refuse a NUL in an email ([bbe6db5](https://github.com/ferryman-data/ferryman/commit/bbe6db575457ab338582fc7a3f5670e2d045f6c4))
* count the rows of a partitioned table keyed by a column named held ([0ca0eff](https://github.com/ferryman-data/ferryman/commit/0ca0effdbab546aef795b2510dc88d52244fe973))
* **engine:** count a retry's wait for a worker from when it was due ([16437db](https://github.com/ferryman-data/ferryman/commit/16437db2d3d7eec19549eabb965bf90936c39bdc))
* **engine:** delete a pipeline without deadlocking with the sweep of its claims ([ecc39e7](https://github.com/ferryman-data/ferryman/commit/ecc39e74adfb4f079d303f9abee1c3947bfdc0af))
* **engine:** keep a numeric past a double's range as a watermark ([ec27549](https://github.com/ferryman-data/ferryman/commit/ec27549025cdd51bdbe4e5d5751b01e402efcc74))
* **engine:** keep the run a pipeline's SLA is measured from ([d5829e9](https://github.com/ferryman-data/ferryman/commit/d5829e9c8be970a3d48dbc1b3e0af561a3f8f62a))
* **engine:** never keep a NaN or an infinite number as a watermark ([d93e9e6](https://github.com/ferryman-data/ferryman/commit/d93e9e6fddecedca3bd84e9f79248c2d5aa61c11))
* **engine:** record a failure whose message holds a NUL ([351d5b4](https://github.com/ferryman-data/ferryman/commit/351d5b4a6d0dd3437dcf40725a18ee512e0a1166))
* **engine:** run no cleanup while the pipeline's row is locked ([c87ff7f](https://github.com/ferryman-data/ferryman/commit/c87ff7fa716726e477587207176ffdadb207af2d))
* escape names and errors in Slack alerts ([fbd7d57](https://github.com/ferryman-data/ferryman/commit/fbd7d57d4933ced018798ab032dccd04c89698ea))
* finish a large transaction under PostgreSQL CDC, and replace a slot the server gave up on ([32d5a61](https://github.com/ferryman-data/ferryman/commit/32d5a616da08268b355d005be35e98bfe0e48da9))
* follow PostgreSQL changes after a database moves to another server ([1613dc4](https://github.com/ferryman-data/ferryman/commit/1613dc45acb703a32e9bd2a6a81f222d701549fc))
* give the Helm chart's liveness probe ten seconds ([ce187b1](https://github.com/ferryman-data/ferryman/commit/ce187b17ede5d8dd12cda046884b0715042d34e5))
* **jobs:** check access before holding a SQL step's connection ([54b4ee5](https://github.com/ferryman-data/ferryman/commit/54b4ee549f4609c7f30c3f7def84bd04b0bd5b80))
* **jobs:** fail a job run whose queued step's pipeline was disabled ([3d8f4ca](https://github.com/ferryman-data/ferryman/commit/3d8f4ca4f0f53cd400e0e8b122c931e49fd87e83))
* **jobs:** hold a SQL step's connection while its job is saved ([454d37c](https://github.com/ferryman-data/ferryman/commit/454d37c49623cdf63a92a34e0b8559bc18efc9f8))
* keep a byte order mark that starts a PostgreSQL text value ([fb49c5b](https://github.com/ferryman-data/ferryman/commit/fb49c5b86267ea399ebe40ab44c8194789ab26e7))
* keep a connection's settings and a row's values out of a run's error ([e3a4ec5](https://github.com/ferryman-data/ferryman/commit/e3a4ec50cbe28a3af62ad3cf8eb6906fb8754d41))
* keep a Delta column whose type changes between a timestamp and a number ([1536b37](https://github.com/ferryman-data/ferryman/commit/1536b37fcc56a1f4ee12ede8c26e4557bd265d93))
* keep a row's values out of a run's error when the connection drops after a refused insert or COPY ([e1845d5](https://github.com/ferryman-data/ferryman/commit/e1845d557f309a4b4bb7dc26c1f7da15ad68db0d))
* keep a row's values out of a run's error when the connection drops as PostgreSQL refuses it ([8bc29da](https://github.com/ferryman-data/ferryman/commit/8bc29da4947916ad0f198009294aa978018d3cad))
* keep an Admin when two demote or delete each other at once ([9e3b30c](https://github.com/ferryman-data/ferryman/commit/9e3b30c7eda760ba1801574aa67876908a11c9e4))
* keep every value a PostgreSQL trigger can put in an error out of a run's ([1ee3c81](https://github.com/ferryman-data/ferryman/commit/1ee3c816c4d64eb85ab596c71551852b655654ec))
* keep the restart of a pipeline enabled while its table was being dropped ([0a63042](https://github.com/ferryman-data/ferryman/commit/0a63042484f4e38e8280e94e97e3baee7395e534))
* keep the web container's address free when the stack runs many workers ([6bf2ea0](https://github.com/ferryman-data/ferryman/commit/6bf2ea06a8b7396cd072b6aac4ffa44c819dfb4a))
* keep the words of a PostgreSQL trigger's refusal out of a run's error ([8065a2b](https://github.com/ferryman-data/ferryman/commit/8065a2bb95ab8e2f8bff413ffe3d4c6deb9b7973))
* list every CDC requirement in the wizard ([0c94769](https://github.com/ferryman-data/ferryman/commit/0c94769e9a20a9a5fcdeb319aceb0111add72e3d))
* list the folder when the change feed has stopped ([efbb338](https://github.com/ferryman-data/ferryman/commit/efbb338f169a06ca66681b627f6d5d2eb6113312))
* never let the delete of one spelling of a SQL Server key take another's row ([1ba0472](https://github.com/ferryman-data/ferryman/commit/1ba047274361bc50be9837901ffcd235606068fc))
* open the Delta table in the folder a name with # or ? says ([d5ce09e](https://github.com/ferryman-data/ferryman/commit/d5ce09eefc14bda002d4f2284a60d3c50b9cce30))
* read a composite that holds bytes the same in a CDC snapshot and its changes ([f534981](https://github.com/ferryman-data/ferryman/commit/f5349810d33426076c07b90b7555cedbfe300aaa))
* read a Delta table that was deleted and written again whole under CDC ([9d21897](https://github.com/ferryman-data/ferryman/commit/9d2189757851b5ef93848096fbe05b78595f149d))
* read a MySQL table whole after a partition's tablespace is imported ([45d78c0](https://github.com/ferryman-data/ferryman/commit/45d78c08be8bed03932865430f378c34a1cebb9f))
* read an S3 object whose upload took longer than ten minutes ([59b3bfa](https://github.com/ferryman-data/ferryman/commit/59b3bfac520d3ee48e52ba7f9d6b4ef30ddbd669))
* read bytes, dates and intervals in a PostgreSQL change as they are ([a4342e6](https://github.com/ferryman-data/ferryman/commit/a4342e6f47cf288d231276b46c3193b5b4996c19))
* read every file after a large upload a restart goes back to ([8a9f616](https://github.com/ferryman-data/ferryman/commit/8a9f61659615550968ebab199413ae11044a131f))
* read rows appended to a blob the change feed found ([c7d535d](https://github.com/ferryman-data/ferryman/commit/c7d535d855d399c2efb70199a91671af1a1b36a7))
* read the last rows once under a SQL Server datetime cursor, and list a schema named db_ ([551ae97](https://github.com/ferryman-data/ferryman/commit/551ae97efe3cf17b1f4fe20a022bc04ce05f148b))
* refuse a Delta read on S3 that the environment would change ([fe86793](https://github.com/ferryman-data/ferryman/commit/fe86793e64c1f0aefab51c4baf7d9f6ef8acb2de))
* refuse a key that a SQL Server table holds in another case from an earlier run ([8b53fb7](https://github.com/ferryman-data/ferryman/commit/8b53fb72de44850c4d082dfe75d91d614813f62d))
* refuse a Parquet file with two columns of one name ([6c71ab6](https://github.com/ferryman-data/ferryman/commit/6c71ab63850803d6da05fbe88dfed49d25c7bcb7))
* refuse a seed password that the app itself would refuse ([e7f2bf2](https://github.com/ferryman-data/ferryman/commit/e7f2bf2bd7c0c8d6eda6e35ce7462d96eb2821ef))
* refuse CDC on a PostgreSQL table whose changes the log can't give ([437d6f9](https://github.com/ferryman-data/ferryman/commit/437d6f92b1699fc1d86f1b576fbbd306407ae037))
* refuse ferryman apply --prune on a directory with no documents ([bbd3611](https://github.com/ferryman-data/ferryman/commit/bbd36114e02b67319b44b1c4587411022c258632))
* refuse keys that a SQL Server table's collation takes for one ([515df30](https://github.com/ferryman-data/ferryman/commit/515df30e0fd19944739f67a89d69825106d6dc0e))
* refuse or widen a number in a folder of files that its column would round ([f16c969](https://github.com/ferryman-data/ferryman/commit/f16c96959abdfcda25f84d6c287b9e04f01d5003))
* reload a pipeline whose table a refused delete had dropped ([c08e7b1](https://github.com/ferryman-data/ferryman/commit/c08e7b116fc922f65d66e4e484b8fe9fd19e0ff7))
* retry a run whose file store failed for a moment, and read long CSV values ([eb27485](https://github.com/ferryman-data/ferryman/commit/eb27485e6621a8501623af85d10d6a5bc53f74f1))
* run migrations with a percent sign in the database password ([0111abd](https://github.com/ferryman-data/ferryman/commit/0111abd46e8ce8017101dbd59fbe7ac9a9add82c))
* **scheduler:** carry on a capped read a pause stopped between parts ([78402ed](https://github.com/ferryman-data/ferryman/commit/78402ed658f66a1b55cd04d6c02d0043873f4d23))
* **scheduler:** hold a resumed pipeline while a job run still owes its first step ([40ef081](https://github.com/ferryman-data/ferryman/commit/40ef081eb3bf24aee958dc12e1dbebab57437613))
* **scheduler:** leave a pipeline to the job run that still owes its step ([3103d93](https://github.com/ferryman-data/ferryman/commit/3103d9304485d4f37709bebd12ef1055fd51ddac))
* **scheduler:** never plan a retry on a set time's slot ([2c942c6](https://github.com/ferryman-data/ferryman/commit/2c942c6f021611b04546c87e0ffade0c92f71745))
* **scheduler:** one pipeline deleted during a tick ends no other's schedule ([b256ab7](https://github.com/ferryman-data/ferryman/commit/b256ab76407cba0a0806f6596f8eecfc74dfc209))
* **scheduler:** run the set times a canceled retry was waiting past ([d4145d9](https://github.com/ferryman-data/ferryman/commit/d4145d92017e6b7760f1afaf65f58626392da6f1))
* **scheduler:** schedule a pipeline taken out of a job, and leave a deleted job's ([beee038](https://github.com/ferryman-data/ferryman/commit/beee03818e53498cbb7967d783f6bd1ae0132305))
* **scheduler:** take a dead worker's run back without deadlocking with a cancel ([692d17c](https://github.com/ferryman-data/ferryman/commit/692d17c3616a06523724c8dc10825e5e81565d81))
* **web:** a tooltip shows after what the pointer rested on was replaced ([18ce67a](https://github.com/ferryman-data/ferryman/commit/18ce67a3cf8b16f92d1176d754779862c136b1b0))
* **web:** hold a form's save while a number box shows what it hasn't applied ([bbedb7e](https://github.com/ferryman-data/ferryman/commit/bbedb7e58f22e0f0a2397247c8c7f50057c0abbe))
* **web:** keep following a run when the API is slow ([8e8aa45](https://github.com/ferryman-data/ferryman/commit/8e8aa45d0ed021460b789c7c92e556d1a935556a))
* **web:** keep lists and pages to what the server last said ([76cda20](https://github.com/ferryman-data/ferryman/commit/76cda20abd0dc357c8d4041e19487af4552be147))
* **web:** keep the caret where it is in a list's filter ([350938c](https://github.com/ferryman-data/ferryman/commit/350938ce0641b84245b7dc1a2446451e04dd47c4))
* **web:** keep the page when a part of it fails to show ([246ae7b](https://github.com/ferryman-data/ferryman/commit/246ae7b8d15fe9e18926a3959575685a1ae50eab))
* **web:** let a date be typed into From and To ([efcc0f5](https://github.com/ferryman-data/ferryman/commit/efcc0f59a2d6cbf2236ee8570ef160751da96f7f))
* **web:** say a pending restart's watermark digit for digit ([d69e7c3](https://github.com/ferryman-data/ferryman/commit/d69e7c3838a629e8537463e9dca5d6638808c7c0))
* **web:** say what rotating a key and removing its maker leave behind ([a7f3702](https://github.com/ferryman-data/ferryman/commit/a7f370293b7c93ab4e6667756d9ac50c906a9c93))
* **web:** say why a request failed when its answer has no words ([c001ea4](https://github.com/ferryman-data/ferryman/commit/c001ea48a724dcc91f21bde8dd696520b1ffd699))
* **web:** show a connection's settings as they run, and keep browser sign-ins out ([827080c](https://github.com/ferryman-data/ferryman/commit/827080c391f5068e21b3604befa54216b47e74b5))
* **web:** take a job over 1 MB, and wait for a slow answer ([691251d](https://github.com/ferryman-data/ferryman/commit/691251d83965512ee678bcca065c04a45b14ad22))
* **web:** take the largest job in any language ([2e4f158](https://github.com/ferryman-data/ferryman/commit/2e4f15812c2427a6464c26ee6b8053da056c94e6))
* **web:** wait for a slow poll as long as nginx does ([d181cc6](https://github.com/ferryman-data/ferryman/commit/d181cc64dbccb5d247896919f05799d0da70bbfc))
* write a Parquet UUID without quotes ([9542e5e](https://github.com/ferryman-data/ferryman/commit/9542e5e537132b295503230c2b63b15a4bbb0ef9))
* write into a PostgreSQL table that is partitioned, has an identity key or is in another encoding ([0c1c98e](https://github.com/ferryman-data/ferryman/commit/0c1c98ece82e7d3fdd3a2314b8dd8dd2ebf9115f))


### Performance

* **scheduler:** read the running jobs' steps once a pass ([ed23bcc](https://github.com/ferryman-data/ferryman/commit/ed23bccc83f09b02d574b26a037fa05fe44fa20a))


### Design

* **web:** a job's schedule is a figure, its parameters a line ([9bb177a](https://github.com/ferryman-data/ferryman/commit/9bb177ac14e273a04379dcc44d3292fb2c643394))
* **web:** a loading page's bars stand inside its cards ([249fbce](https://github.com/ferryman-data/ferryman/commit/249fbced0fc4d116b9dac2dd09e34ebf1849ef00))

## [0.68.0](https://github.com/ferryman-data/ferryman/compare/v0.67.1...v0.68.0) (2026-12-22)


### ⚠ BREAKING CHANGES

* migration 0064 renames the stored background CURRENT to WAVES. Run `alembic upgrade head` (the migrate step) when upgrading.
* migration 0063 adds the users.background column. Run `alembic upgrade head` (the migrate step) when upgrading.

### Features

* choose the background behind the pages in the account menu ([8fbbb0d](https://github.com/ferryman-data/ferryman/commit/8fbbb0d50a6c13b87579745414ee5ce48d2ded35))
* **web:** a pipeline's charts have a Refresh ([e364c91](https://github.com/ferryman-data/ferryman/commit/e364c91121fc0067252d859a3c1e9539a54554f0))


### Bug fixes

* style the Cancel run button in an opened run row ([053cea7](https://github.com/ferryman-data/ferryman/commit/053cea7d9aa22e0f9899af89176731d4b3762a0b))
* **web:** a highlighted diagram card keeps its solid fill ([1a17524](https://github.com/ferryman-data/ferryman/commit/1a17524e892057b67cbab89334458e4a4977f5f8))


### Design

* Cancel run says it is destructive in red words ([9aa8973](https://github.com/ferryman-data/ferryman/commit/9aa8973ffc3ba4bc127f7f4cb9c8cbea0d0d6b80))
* Soft Glass, panes of glass over a background ([e8037b2](https://github.com/ferryman-data/ferryman/commit/e8037b27e8ccbb75817a7e2bea4681c0d4d0e829))
* the Current background is named Waves ([f29b09d](https://github.com/ferryman-data/ferryman/commit/f29b09d05472db12e84c1fbc5bcbc3a6be189f1e))
* **web:** a card's Refresh stands by its title and turns when pressed, its filters at the right ([79c9780](https://github.com/ferryman-data/ferryman/commit/79c97802d202fbb76626969073cda88b56aac354))
* **web:** a card's title is inside its card, charts show no table switch, and a row's buttons sit on its row ([151e684](https://github.com/ferryman-data/ferryman/commit/151e68421dbf076959cce4e8a16d16312b496fba))
* **web:** a card's title is medium weight ([0afb53b](https://github.com/ferryman-data/ferryman/commit/0afb53b8b2f2d7d7c71a27d3c3614d46006df961))
* **web:** a table's frame says when it pans, and only then are a row's actions filled ([fb188ec](https://github.com/ferryman-data/ferryman/commit/fb188ec33fe74e05b3c25e64ae8f24b1a5d92289))
* **web:** the Waves background is a heavy swell ([f039eec](https://github.com/ferryman-data/ferryman/commit/f039eecaff6336e9a978e793e46b602fdd123dc4))

## [0.67.1](https://github.com/ferryman-data/ferryman/compare/v0.67.0...v0.67.1) (2026-12-20)


### Design

* one drawing means one thing in the menu ([c092f03](https://github.com/ferryman-data/ferryman/commit/c092f037538d9bd36e33a98e68171bd2adbc1b07))

## [0.67.0](https://github.com/ferryman-data/ferryman/compare/v0.66.0...v0.67.0) (2026-12-14)


### ⚠ BREAKING CHANGES

* a pipeline that copies a column the destination holds less of (a SQL Server time of seven digits into PostgreSQL or Blob Storage, a numeric of no declared precision into SQL Server, Blob Storage or Snowflake) and whose loss nobody has accepted ends CONFIG_ERROR on its next run. Accept the data loss on the pipeline's page, or stop copying the column, and run it again.
* migration 0062 adds the `secret_stores` table. Run the migrations when upgrading.

### Features

* a run stops on data loss nobody accepted ([f608b1c](https://github.com/ferryman-data/ferryman/commit/f608b1c99bc0c9af3a737fb3b9e223ec89c47109))
* read a connection's secret from a secret store (Azure Key Vault) ([867e030](https://github.com/ferryman-data/ferryman/commit/867e030f36e6358ca1d9c5c368a9b6c7ee598798))
* the edit form asks before a change makes a column lose data ([972dc58](https://github.com/ferryman-data/ferryman/commit/972dc5872a8e7d2ec80cd3ae3be4f09ab237b668))


### Bug fixes

* a run takes no lock on its pipeline before the table is prepared ([85e4a9a](https://github.com/ferryman-data/ferryman/commit/85e4a9a1bee789b1dd5f8516b146a99482426443))
* a stopped run keeps its schema changes, holds no lock while the table is prepared, and an editor can pre-flight ([8e72d1b](https://github.com/ferryman-data/ferryman/commit/8e72d1b153e3cc4c5af0aa72aeb6f05823e8c3b3))
* **web:** a pipeline's data-loss notice no longer says its latest run stopped ([a91f6f8](https://github.com/ferryman-data/ferryman/commit/a91f6f8d336c9d39c6964c900658a5b4eabe030a))
* **web:** keep the Organization name's required mark on the label's line ([aa10ac0](https://github.com/ferryman-data/ferryman/commit/aa10ac0c48a461ca625e831df64fa1d32f9b720b))


### Performance

* a change read's first run takes its snapshot by batches ([5bf5092](https://github.com/ferryman-data/ferryman/commit/5bf5092419fd6dbf00b120b9fd9f63afa1b51bec))
* **postgres:** a change read's first snapshot is inserted plainly into an empty table ([84d9440](https://github.com/ferryman-data/ferryman/commit/84d9440764e3c8eeff352b8d823613a641e5b081))
* read a folder's Parquet files by batches ([6ef75c7](https://github.com/ferryman-data/ferryman/commit/6ef75c716bc22e2421863c3ae485fb3a3b413f73))
* read MySQL and MariaDB by batches ([38e5133](https://github.com/ferryman-data/ferryman/commit/38e5133608a5a5ffbed5cb6e0d4cf6bb93ea6407))
* stage binary columns into SQL Server by batches ([1cdf31c](https://github.com/ferryman-data/ferryman/commit/1cdf31c78c53b1fbf737a11a040747a5b1971cfd))
* stage PostgreSQL's batches into a Delta table ([e035afc](https://github.com/ferryman-data/ferryman/commit/e035afc90b4f9ab618abb965d554cb93c9d881a0))
* stage SQL Server's and MySQL's batches into a Delta table ([ce447fb](https://github.com/ferryman-data/ferryman/commit/ce447fb020264d2b29e3a74c48a31b8026df42ba))


### Design

* **web:** a date filter opens the app's calendar ([8441841](https://github.com/ferryman-data/ferryman/commit/8441841496cbaa04e4404dde73dc9c7c4f00d179))

## [0.66.0](https://github.com/ferryman-data/ferryman/compare/v0.65.0...v0.66.0) (2026-12-11)


### ⚠ BREAKING CHANGES

* migration 0061 adds the schema_change_events table and copies in the schema changes of the runs still kept. Run `alembic upgrade head` before starting the new version.

### Features

* a window and a chart of runs on Overview, and 15 rows a page ([176a48e](https://github.com/ferryman-data/ferryman/commit/176a48eec91fba8bb888300e1c631c64e08f68c1)), closes [#638](https://github.com/ferryman-data/ferryman/issues/638)
* keep a table's schema changes after their runs are deleted ([fb0a307](https://github.com/ferryman-data/ferryman/commit/fb0a30723367041b1ac9cad9f4c8cd8101e05014))
* **web:** filter runs by a range of days, and pipelines by source and destination ([7cd12ad](https://github.com/ferryman-data/ferryman/commit/7cd12ad5c40eea07b32c398572c0999b16a9bb3b)), closes [#639](https://github.com/ferryman-data/ferryman/issues/639)
* **web:** show a table's schema changes on the Catalog ([8ba4332](https://github.com/ferryman-data/ferryman/commit/8ba43322c5b5e6edf9fc011db270f3e4b1f85a0f))


### Bug fixes

* give a Delta merge only the rows it writes, so a large full load no longer runs out of memory ([6de525e](https://github.com/ferryman-data/ferryman/commit/6de525ea4c7a2bd96d6149c71c5949b94c2b09b5))
* keep a float on records where SQL Server can't write its every digit, and ask for no page after a cancel ([a9b842f](https://github.com/ferryman-data/ferryman/commit/a9b842f3955c5e3be19dda536f6a9cb0cf6a1901))
* merge into a Delta table that holds one key twice ([2207df5](https://github.com/ferryman-data/ferryman/commit/2207df5b756ee2b3cea08ec9a4f81da0e3c92ef5))
* size a SQL Server bulk copy by copies of that size, and send a write's last few rows with the copy before them ([088eed3](https://github.com/ferryman-data/ferryman/commit/088eed3c5046570165e2f9006e0e3c2b5fac6426))
* write the bytes inside a PostgreSQL bytea[] to Delta, never their addresses in memory ([5fcba48](https://github.com/ferryman-data/ferryman/commit/5fcba480ed4b0a018416b49a71bc2b3e8aba832a))
* write the bytes inside a PostgreSQL bytea[] to SQL Server, never their addresses in memory ([229f96e](https://github.com/ferryman-data/ferryman/commit/229f96ed5de4c9eac43ec091830b9fcb0c8727a5))


### Performance

* hand SQL Server's rows over by batches, as the server's own text of each value ([c70b817](https://github.com/ferryman-data/ferryman/commit/c70b817765bc076f0620c25f55c28f097226d906))
* read PostgreSQL's rows into SQL Server by batches ([1e81eef](https://github.com/ferryman-data/ferryman/commit/1e81eef074fe6d4545b5ac22e01e47ba162d6c42))

## [0.65.0](https://github.com/ferryman-data/ferryman/compare/v0.64.1...v0.65.0) (2026-12-08)


### Features

* let a SQL Server pipeline lock the whole table it writes ([18005ab](https://github.com/ferryman-data/ferryman/commit/18005abee7a00f7ea2ee52341c18942278449e1a))
* **web:** filter a list of runs by minimum rows and minimum seconds ([81642fb](https://github.com/ferryman-data/ferryman/commit/81642fbd380a7451c57699fbd03299882bffdf26))


### Design

* **web:** name read, write and delete strategies in words ([cd56f34](https://github.com/ferryman-data/ferryman/commit/cd56f341b2d9ac2abe051591bf9524069c126d99))
* **web:** the share of a run's time in a card of its own, and charts that draw in from the left ([f95ec14](https://github.com/ferryman-data/ferryman/commit/f95ec14f6ed5ce4b4b5432157bcb068ca473cb9d))

## [0.64.1](https://github.com/ferryman-data/ferryman/compare/v0.64.0...v0.64.1) (2026-12-08)


### Bug fixes

* send a SQL Server bulk copy again when its connection drops ([9715673](https://github.com/ferryman-data/ferryman/commit/97156731870aa6b4d2f452069b5b6ebdfa93ba08))
* **web:** a read setting's number box shows a ten-digit number ([79cc825](https://github.com/ferryman-data/ferryman/commit/79cc8258bd3e9c2a4279a01518b2794eac6f5b47))
* **web:** an opened row closes all the way, without a jump ([b591727](https://github.com/ferryman-data/ferryman/commit/b5917273598ce434b7b3565c00d03044d946e836)), closes [#619](https://github.com/ferryman-data/ferryman/issues/619)

## [0.64.0](https://github.com/ferryman-data/ferryman/compare/v0.63.0...v0.64.0) (2026-12-06)


### ⚠ BREAKING CHANGES

* the SQL Server destination stores a float exactly, where it once read the float's text (5e-324 landed as 0). Where a float or real column is in the pipeline's key and a row loaded before holds another float than the source's, that row no longer matches and the value is inserted as a second row: restart that pipeline from the beginning into a new destination table.
* the PostgreSQL source reads intervals in the default style (IntervalStyle = postgres) whatever the database or role sets. On a source set to another style, an interval column the destination holds as text is rewritten once, and a typed interval that had landed wrong is corrected. Where such a text-held interval column is in the pipeline's key, rows loaded before no longer match and each is inserted again: restart that pipeline from the beginning into a new destination table.
* migration 0060 adds three columns to pipeline_runs (claimed_at, read_seconds and stage_seconds). Run the migration before starting the new images.
* the SQL Server destination reads a value carried as text for a number, date, time, uniqueidentifier or binary column only in its plain or ISO 8601 form. Text that only SQL Server's own parser accepted (an empty string or padded digits for a number, a date in another form, a GUID without hyphens) is now a configuration error. A float is stored exactly, so a row whose float SQL Server once read from text may be rewritten once.

### Features

* answer how long runs waited for a worker, hour by hour ([6578108](https://github.com/ferryman-data/ferryman/commit/6578108baa592701068e5578b139d8b2365bd59f))
* record how long a run read and how long it staged ([676cfd9](https://github.com/ferryman-data/ferryman/commit/676cfd9412eb54e9bba13bfabc63f06ff5ef1a9d))
* show a pipeline's throughput, its anomalies and where its time goes ([6e5e236](https://github.com/ferryman-data/ferryman/commit/6e5e236e8ba38cb5f60da22ebce3b39a6530391d))
* the throughput trend reaches back through rated runs ([01075ee](https://github.com/ferryman-data/ferryman/commit/01075eec87f058a0bc28463c8fe86ae8b4a15ca2))


### Bug fixes

* keep a full load with a column held as text on records ([283a675](https://github.com/ferryman-data/ferryman/commit/283a67527cdcc704ce8fab4268ec3db6b9ef1fe8))
* keep the upsert for a first load into a table with a statement trigger on update ([949e02f](https://github.com/ferryman-data/ferryman/commit/949e02fa82461c9c2e7328bba7ef326cbb08185f))
* land an array that doesn't begin at 1 by batches as records land it ([bdcc308](https://github.com/ferryman-data/ferryman/commit/bdcc308288aeea26b1ba8b3e04a60bd04c14a79c))
* read a composite's bytea by batches as a record carries it ([ee2176a](https://github.com/ferryman-data/ferryman/commit/ee2176a9252b78e5e51ce4fd6bd946509063da9c))
* read floats and text-carried arrays by batches as a record carries them ([c1a8e8c](https://github.com/ferryman-data/ferryman/commit/c1a8e8c57eb475e9293fcaf7de0118c79cbfd333))
* read intervals from PostgreSQL in the default style, whatever the database sets ([f6dda9b](https://github.com/ferryman-data/ferryman/commit/f6dda9b649346df46af6b646f356955738ca3c5e))
* stage a decimal of all 38 digits instead of refusing it ([dbdf824](https://github.com/ferryman-data/ferryman/commit/dbdf824f486eb4cc5697e380e4961095338992f3))


### Performance

* a SQL Server merge of few rows into many finds them by the key ([03187fd](https://github.com/ferryman-data/ferryman/commit/03187fd38cb85d7122390f7012b7e103bd70ad8e))
* hand a full load from PostgreSQL to PostgreSQL over as batches of the server's own text ([0836001](https://github.com/ferryman-data/ferryman/commit/08360012ee7cc49d5316fabe65fbd9e02d610659))
* index the SQL Server merge's latest rows by their key ([4572fae](https://github.com/ferryman-data/ferryman/commit/4572fae7b3ca6043066e4c1c3bcb23e133fdb687))
* insert a first load into PostgreSQL plainly ([4e9dc28](https://github.com/ferryman-data/ferryman/commit/4e9dc288530fc425e0eb36dd838c7569932b86ae))
* read incremental loads and tables with enums or ranges by batches ([c6511d0](https://github.com/ferryman-data/ferryman/commit/c6511d0e9ef169f1380ff03c08f642c21505c30b))
* stage SQL Server columns as their own types and merge from staging ([dd35ffd](https://github.com/ferryman-data/ferryman/commit/dd35ffd7b469149925b858c69d09fb0f98744bab))


### Documentation

* record that exact floats are a breaking change for a float in the key ([30b34f2](https://github.com/ferryman-data/ferryman/commit/30b34f2ea2a033a64e38ee67648d1af05cf7775e))
* record that the interval fix is a breaking change for a key held as text ([ef22e9b](https://github.com/ferryman-data/ferryman/commit/ef22e9b99c286d2d0ee6e446d29651d7e4f387a1))

## [0.63.0](https://github.com/ferryman-data/ferryman/compare/v0.62.0...v0.63.0) (2026-12-04)


### ⚠ BREAKING CHANGES

* migration 0059 adds `process_id` to pipeline_runs and sql_step_runs. Run `alembic upgrade head` before starting this version.
* migration 0058 rewrites existing audit events (data only). Run `alembic upgrade head` before starting this version.
* migration 0057 adds the processes table: run `alembic upgrade head`. A custom role sees the Processes page only once it is given processes:view.

### Features

* a Helm chart for Kubernetes, published with each release ([fadcdd7](https://github.com/ferryman-data/ferryman/commit/fadcdd7e55317736bb7e8e9e2bda42d0e8475e61)), closes [#427](https://github.com/ferryman-data/ferryman/issues/427)
* a Processes page for the scheduler and the workers ([83d26b3](https://github.com/ferryman-data/ferryman/commit/83d26b3ea6ce8812bec957639772d816358193b1))
* cap a Cosmos DB change feed read by documents per run ([24269ab](https://github.com/ferryman-data/ferryman/commit/24269abb323d3415d5177abc755961c047fa6edf))
* name runs in the audit log and filter it by a target's name ([e089ccd](https://github.com/ferryman-data/ferryman/commit/e089ccd063e0fce1e9ae68c604e41712ed897ff1))
* the Processes page shows each process's memory and CPU ([d56f2de](https://github.com/ferryman-data/ferryman/commit/d56f2deb2b68a44dce3c2b9aefc5e164a3e2cff8))


### Bug fixes

* don't offer Rows per run for a source that can't be capped ([37ceb6a](https://github.com/ferryman-data/ferryman/commit/37ceb6a90aca4d96ffa33f2e8eb9dc566f98c4bc))
* say that a file limit is taken off by setting 0 ([397f793](https://github.com/ferryman-data/ferryman/commit/397f793e027765f8c6fa11d4e71d0153611fc4e2))
* show a run only on the worker that claimed it when two share a worker id ([cb3be7e](https://github.com/ferryman-data/ferryman/commit/cb3be7e7080e3dd4d458cb7243fcc4acc02007c6))


### Performance

* stage 20,000 rows a batch by default ([695ffb6](https://github.com/ferryman-data/ferryman/commit/695ffb6fd36a3f94513db0ac582246231f26576d))
* stage SQL Server rows as one JSON statement a batch ([a24de19](https://github.com/ferryman-data/ferryman/commit/a24de19dd456322960174f2496f50144673a0120))
* stage SQL Server rows by bulk copy ([dd350e2](https://github.com/ferryman-data/ferryman/commit/dd350e28c28404aae34da4db49c3a085d59f4b67))


### Design

* a larger up or down badge on the Processes page ([2f059a3](https://github.com/ferryman-data/ferryman/commit/2f059a37496c9650ea5b99abd0c7146b699a2df5))
* the Processes page says up or down with an arrow ([f991a3c](https://github.com/ferryman-data/ferryman/commit/f991a3c9fd599bf6035a1838f5d2ce35659f044a))
* the Processes page's up or down badge sits before the name ([290903b](https://github.com/ferryman-data/ferryman/commit/290903b75c0575db2a20964771f3e84337b9c9a7))

## [0.62.0](https://github.com/ferryman-data/ferryman/compare/v0.61.1...v0.62.0) (2026-12-03)


### Features

* runs are filtered by Running, Succeeded, Failed or Canceled ([c5f0f74](https://github.com/ferryman-data/ferryman/commit/c5f0f74ba2af9fd440243a5561d083dcc32147a0))


### Bug fixes

* a status badge in a page's subtitle stands off the words beside it ([eb8fe88](https://github.com/ferryman-data/ferryman/commit/eb8fe8883e779ba8d864b85d2f81b21f86ea8ad2))


### Design

* a job run's steps are lines across a tray, in columns ([c9842c5](https://github.com/ferryman-data/ferryman/commit/c9842c5a9f83e4d0281b2ca36e92847add0bca52))
* a SQL step's values on a job run's page are its Parameters ([23cd74a](https://github.com/ferryman-data/ferryman/commit/23cd74afa832297f6db5c19e3a7c3c7933328489))
* a toast is the material, and its shadow is whole ([a941b05](https://github.com/ferryman-data/ferryman/commit/a941b05e5ae8f497fc3b60dc9897986fbda53685))
* what is chosen is named in the accent ([028b0be](https://github.com/ferryman-data/ferryman/commit/028b0bee607c5883568e85d5763fb6d5571732eb))
* what is dismissed eases away ([f8f148f](https://github.com/ferryman-data/ferryman/commit/f8f148fefb62d09dd053f8667f1a2a8cc050ac4f))

## [0.61.1](https://github.com/ferryman-data/ferryman/compare/v0.61.0...v0.61.1) (2026-12-03)


### Design

* one material, depth in place of fills and outlines ([c3d9deb](https://github.com/ferryman-data/ferryman/commit/c3d9deb4174d6022fa85ec5a18e377ce6be6642b))

## [0.61.0](https://github.com/ferryman-data/ferryman/compare/v0.60.0...v0.61.0) (2026-12-03)


### ⚠ BREAKING CHANGES

* a table on SQL Server or in Delta that holds a source numeric with a negative scale (numeric(5,-2)) as decimal(5,2) now meets decimal(7,0). Its pipeline stops with a type change unless it is set to rebuild the column, and a key column is never rebuilt: change that column yourself. A column made on Snowflake, SQL Server or Delta for a source type that only begins like a built-in one (an enum named numeric_kind) meets text the same way.

### Bug fixes

* a parameter's default stays when its own type is picked again ([15dd547](https://github.com/ferryman-data/ferryman/commit/15dd547bef74bb87d8b1dc9daa034ce000d77dc2))
* a source type is read whole, never by how its name begins ([d73ede9](https://github.com/ferryman-data/ferryman/commit/d73ede953f4c0299366442abdbd400c61a4edad2))


### Documentation

* record what the type fix means for a table made before it ([b44ea9a](https://github.com/ferryman-data/ferryman/commit/b44ea9ae239f9570555e3885f2f86ede0eeff290))

## [0.60.0](https://github.com/ferryman-data/ferryman/compare/v0.59.0...v0.60.0) (2026-12-03)


### ⚠ BREAKING CHANGES

* migration 0056 adds columns to jobs, job_runs, sql_step_runs and pipeline_runs: run `alembic upgrade head`. A SQL step whose text already holds double braces that begin with run, params or steps (`{{ run… }}`) is now read as a parameter, and a job with one that names nothing Ferryman knows is refused when it is next saved and fails at that step when it runs.

### Features

* a job's SQL steps take parameters ([03b9ee5](https://github.com/ferryman-data/ferryman/commit/03b9ee58d1de34ac57e845aba8e76136c7acbafc))
* a SQL step's form lists the values it can name ([f69b0be](https://github.com/ferryman-data/ferryman/commit/f69b0be2ab62825df74a5922ad6927ef9750e693))


### Bug fixes

* a blank text default stays as saved until its box is changed ([7949b36](https://github.com/ferryman-data/ferryman/commit/7949b36245ea640e8ee3ce4ffb3adf25166d39bf))
* a job run keeps its finished steps' values, and says truly whether it can be retried ([c64fd91](https://github.com/ferryman-data/ferryman/commit/c64fd910b31bf96cb4b4bf7e53cf7a042c4734d9))
* a timestamp parameter with no UTC time is refused, not an error ([678eb14](https://github.com/ferryman-data/ferryman/commit/678eb1412ce76c165b2f6a5375d58c2f208ba52c))

## [0.59.0](https://github.com/ferryman-data/ferryman/compare/v0.58.1...v0.59.0) (2026-12-02)


### ⚠ BREAKING CHANGES

* migration 0055 adds pipelines.unverified_key. A pipeline that reads a view, or whose key the source table no longer proves unique, now stops with a configuration error until its key is accepted in the pipeline's settings.

### Features

* pick any key a table declares, and accept one the source can't prove ([4191a4f](https://github.com/ferryman-data/ferryman/commit/4191a4fb61959889c6396a23aeda6303f863244d))

## [0.58.1](https://github.com/ferryman-data/ferryman/compare/v0.58.0...v0.58.1) (2026-12-02)


### Bug fixes

* a SQL step on Snowflake runs in the connection's schema ([dce36ab](https://github.com/ferryman-data/ferryman/commit/dce36ab75d072ecde60970d81c3299c57f10cd2a))

## [0.58.0](https://github.com/ferryman-data/ferryman/compare/v0.57.0...v0.58.0) (2026-12-02)


### ⚠ BREAKING CHANGES

* migration 0054 adds job_runs.ended_steps. Run `alembic upgrade head` when upgrading.

### Bug fixes

* a job retry says what it runs again, and where it began ([88120a7](https://github.com/ferryman-data/ferryman/commit/88120a7561119a8388f78ae2350a3f6a20a3b13f))
* a job's step still ahead of the run is Not started, never Waiting ([44b24a1](https://github.com/ferryman-data/ferryman/commit/44b24a17d223e6237987063f022230afc206514b))
* a job's step that never started beside the one that failed shows Not run ([3dc5fcd](https://github.com/ferryman-data/ferryman/commit/3dc5fcd952f93f19bbedc574729bb77c2b931a9c))
* a page heading's actions wrap on a phone ([0b8acca](https://github.com/ferryman-data/ferryman/commit/0b8acca4d2700f19442e1a6bcf7614a54e093410))
* a run that failed while connecting no longer reads "never started" ([ff8b674](https://github.com/ferryman-data/ferryman/commit/ff8b6740da74cb288639834a83e37ba41c5ab341))
* Delete on a pipeline that is a job's step says why, and opens no dialog ([dd9e61a](https://github.com/ferryman-data/ferryman/commit/dd9e61ab93f1c76063d6970a0140171ec0e1e318))
* the No access page names a custom role, not its id ([1ad6e1a](https://github.com/ferryman-data/ferryman/commit/1ad6e1ae076fd9dffc99ee432956bcbfc2c7e80c))
* the wizard asks for a folder of a folder source, and its review lists the read settings ([88d2297](https://github.com/ferryman-data/ferryman/commit/88d22975702989c01c2e4fde6059a99779a3079d))

## [0.57.0](https://github.com/ferryman-data/ferryman/compare/v0.56.0...v0.57.0) (2026-12-01)


### Features

* cap an incremental read of a folder by files per run ([47dfb32](https://github.com/ferryman-data/ferryman/commit/47dfb321ac11d7f1040341baba3051244dd90a2d))


### Bug fixes

* a folder's file that doesn't fit its columns no longer stops an incremental pipeline for good ([07e1d68](https://github.com/ferryman-data/ferryman/commit/07e1d684e168f760ea0cdb9d6d26c7443df83480))
* a job run ends when a step fails beside one that is paused or held ([ff3d25f](https://github.com/ferryman-data/ferryman/commit/ff3d25f24659d5f6264d74deb7c15fc10c45f584))

## [0.56.0](https://github.com/ferryman-data/ferryman/compare/v0.55.0...v0.56.0) (2026-11-30)


### ⚠ BREAKING CHANGES

* a pipeline reading a folder that already holds .csv.gz, .jsonl.gz or .ndjson.gz files beside plain ones of its format reads those files too from its next run.

### Features

* read gzip CSV and JSON Lines files from Blob Storage and S3 ([5ba1da2](https://github.com/ferryman-data/ferryman/commit/5ba1da2927e770426fdd53cb9cbd2e4240e3a4eb))

## [0.55.0](https://github.com/ferryman-data/ferryman/compare/v0.54.0...v0.55.0) (2026-11-30)


### Features

* read a Cosmos DB change feed's ranges at once ([17160a3](https://github.com/ferryman-data/ferryman/commit/17160a326ac33377ef6d73635d4130a27345977d))

## [0.54.0](https://github.com/ferryman-data/ferryman/compare/v0.53.2...v0.54.0) (2026-11-30)


### ⚠ BREAKING CHANGES

* a job no longer starts while a connection one of its steps uses is paused or disabled. Before, it ran the steps ahead of that one and then waited. Run now, Run from step and a retry are refused (409) for as long as the connection is held.

### Features

* a paused or disabled connection holds the jobs that use it ([ce73207](https://github.com/ferryman-data/ferryman/commit/ce732077357ba11c4f1eb21fbba33635e34f8846))


### Bug fixes

* a held job that is paused or manual keeps its own reason for no next run ([cd82647](https://github.com/ferryman-data/ferryman/commit/cd826474fbb398b2195c10a1d34a579cbc8de303))


### Design

* a job's page shows its steps as a diagram or a list ([d4554a8](https://github.com/ferryman-data/ferryman/commit/d4554a85d8babd3e705c548658a285ee45e4136c))
* the Pipelines menu link takes the diagram's pipeline glyph ([99c8552](https://github.com/ferryman-data/ferryman/commit/99c8552b2b4ac691504967a4b16bf2c7133bc968))
* the Restricted tag is magenta ([312f19e](https://github.com/ferryman-data/ferryman/commit/312f19ee2b635d5211e56c87b9056614bc0ed566))
* the Runs list names the job that started a run ([3f8ee7e](https://github.com/ferryman-data/ferryman/commit/3f8ee7e18ea3bf198c1dd1331fa0d9d66db4539d))

## [0.53.2](https://github.com/ferryman-data/ferryman/compare/v0.53.1...v0.53.2) (2026-11-30)


### Bug fixes

* refuse Run now while a job run holds the pipeline's step ([dc2fa96](https://github.com/ferryman-data/ferryman/commit/dc2fa965df83ea3594564770256294aa79f56a60))

## [0.53.1](https://github.com/ferryman-data/ferryman/compare/v0.53.0...v0.53.1) (2026-11-30)


### Design

* draw Data flow and a job's flow as one diagram ([164ae9d](https://github.com/ferryman-data/ferryman/commit/164ae9ddfb31b54b2bfbf40da57b69f6c85d1f3c))

## [0.53.0](https://github.com/ferryman-data/ferryman/compare/v0.52.0...v0.53.0) (2026-11-29)


### ⚠ BREAKING CHANGES

* migration 0053 adds start_position, skipped and retry_of to job_runs. Run the migrations before starting this version.
* migration 0052 adds job_runs.waiting_since and waiting_alert_at. A new setting, FERRYMAN_JOB_WAITING_ALERT_SECONDS, is read by the scheduler.
* migration 0051 adds pipeline_runs.cancel_cause. A job run that reaches a paused pipeline now waits for it instead of failing.

### Features

* a job's flow, a page for each job run, and fuller job details ([c360906](https://github.com/ferryman-data/ferryman/commit/c36090679a0bc32d18bda143acad559ad27ddee7))
* alert when a job run has waited too long on a person ([94ff54c](https://github.com/ferryman-data/ferryman/commit/94ff54ce98c989893f123a05353c1fe227f75f68))
* jobs on Data flow, Runs and Overview ([888a71c](https://github.com/ferryman-data/ferryman/commit/888a71cb3924bb01dbe4d8ad1126c3b153d7bce5))
* retry a job run from the step it stopped at, or run a job from a chosen step ([eb16e27](https://github.com/ferryman-data/ferryman/commit/eb16e27d1bd5f6c23f60588f96a8677ebaf7f80e))


### Bug fixes

* a capped pipeline that is a job's step is read to the end before the next step ([9bcbf01](https://github.com/ferryman-data/ferryman/commit/9bcbf0183eb4f400d0fdac940b33bfc9d68ed909))
* a paused pipeline holds its job's step, and its waiting retry, until it is resumed ([e20efda](https://github.com/ferryman-data/ferryman/commit/e20efda0dc403f8760d01da498728afb556a7d01))

## [0.52.0](https://github.com/ferryman-data/ferryman/compare/v0.51.0...v0.52.0) (2026-11-29)


### ⚠ BREAKING CHANGES

* migration 0049 puts each user's organization and role back on the user and drops the memberships table. An account that was in several organizations stays in the one it joined first, with its role there, and leaves the others' teams. An organization left with no user keeps its data, with its active pipelines and jobs paused. Run the migration before starting this version. POST /auth/organization and POST /organizations are removed, /me and POST /auth/login no longer return organizations, POST /users answers 409 for an email that already has an account, and the X-Ferryman-Organization header is ignored.

### Features

* go back to one organization per deployment ([16c5143](https://github.com/ferryman-data/ferryman/commit/16c5143eeb71e9a5eccddf909df662af81d40c72))


### Bug fixes

* ask for jobs:sql to raise a SQL step's retries ([0f6fd67](https://github.com/ferryman-data/ferryman/commit/0f6fd6729e0ac3deb27d03648954c2ef7e171e89))
* say what a waiting job step waits on ([211b58b](https://github.com/ferryman-data/ferryman/commit/211b58ba07b4d413db9a80d9910d1cabe53cc2e2))
* say what canceled a job's waiting retry ([3669c7d](https://github.com/ferryman-data/ferryman/commit/3669c7da6ced81704a4286ac62ba75b2591d7b14))
* show a SQL step's error only to who may use its connection ([2d59686](https://github.com/ferryman-data/ferryman/commit/2d59686d569adbb4002f15f537965d7ca2ee59d5))

## [0.51.0](https://github.com/ferryman-data/ferryman/compare/v0.50.0...v0.51.0) (2026-11-29)


### ⚠ BREAKING CHANGES

* migration 0048 adds job_steps.with_previous. Run `alembic upgrade head` before starting this version.
* migration 0047 adds pipeline_runs.source_stats. Run alembic upgrade head before starting this version.

### Features

* keep a Cosmos DB container's size and partition statistics with each run ([a093a4a](https://github.com/ferryman-data/ferryman/commit/a093a4a2c9ef9099dd3a7d80f870161bee654e41))
* read Azure Cosmos DB's change feed as CDC ([e922817](https://github.com/ferryman-data/ferryman/commit/e9228178b280225c232b4feafaced9889772b312))
* run a job's steps side by side ([c72da1a](https://github.com/ferryman-data/ferryman/commit/c72da1a4c6fe603d6023cd52e2b72bbc36eb9a74))
* keep the request units a Cosmos DB run's reads were charged ([34998cd](https://github.com/ferryman-data/ferryman/commit/34998cd778a24850ff63e971106b5d2e2962ba53))
* set Cosmos DB's documents per request on the pipeline ([acd4b74](https://github.com/ferryman-data/ferryman/commit/acd4b74bcd71283db9f6275fcaeb3e733d0bea98))

## [0.50.0](https://github.com/ferryman-data/ferryman/compare/v0.49.1...v0.50.0) (2026-11-28)


### ⚠ BREAKING CHANGES

* migration 0046 adds the jobs, job_steps, job_runs and sql_step_runs tables and pipeline_runs.job_run_id. Run `alembic upgrade head` before starting the new images. Workers now also run jobs' SQL steps, and the scheduler advances job runs.

### Features

* jobs run pipelines and SQL steps in a set order ([27ac261](https://github.com/ferryman-data/ferryman/commit/27ac261b3462601cd89d925503fa2f816e2be8d8)), closes [#213](https://github.com/ferryman-data/ferryman/issues/213)

## [0.49.1](https://github.com/ferryman-data/ferryman/compare/v0.49.0...v0.49.1) (2026-11-28)


### Bug fixes

* a Data Lake Storage directory is never read as a file ([8c8a198](https://github.com/ferryman-data/ferryman/commit/8c8a1986d5d8df786584559c87ce36a34592f647))
* a refused single sign-on logs the provider's error code ([9581a0b](https://github.com/ferryman-data/ferryman/commit/9581a0b3b225aeeffcbf5e96c93776746ff8d489))
* an archived file in S3 or Blob Storage ends the run with an error naming it ([623996d](https://github.com/ferryman-data/ferryman/commit/623996d0d722d388839c9f3f4c9b7c894163e660))
* single sign-on takes any RSA signature from a key that names no algorithm ([d72a79a](https://github.com/ferryman-data/ferryman/commit/d72a79af2b94a727df9243b4b3fc00fb093283ed))

## [0.49.0](https://github.com/ferryman-data/ferryman/compare/v0.48.0...v0.49.0) (2026-11-28)


### Features

* MySQL / MariaDB source ([18bb69c](https://github.com/ferryman-data/ferryman/commit/18bb69c1f0955c629897c301b7ac184b379d61ca))

## [0.48.0](https://github.com/ferryman-data/ferryman/compare/v0.47.0...v0.48.0) (2026-11-27)


### Features

* license Ferryman under Apache 2.0 with the Commons Clause ([a57f7e6](https://github.com/ferryman-data/ferryman/commit/a57f7e631a5d63fb31c3eb78ca76471788ad1ce8))

## [0.47.0](https://github.com/ferryman-data/ferryman/compare/v0.46.0...v0.47.0) (2026-11-27)


### ⚠ BREAKING CHANGES

* migration 0045 adds users.theme. Run `alembic upgrade head` when upgrading.

### Features

* keep a user's theme choice with their account ([c7dc220](https://github.com/ferryman-data/ferryman/commit/c7dc220f7f5c500ac3126852cfdd2463872d66cb))


### Design

* the account menu takes the sidebar's colors ([c0befbd](https://github.com/ferryman-data/ferryman/commit/c0befbd254037574b15fe042efe744a8d9c07b1b))

## [0.46.0](https://github.com/ferryman-data/ferryman/compare/v0.45.0...v0.46.0) (2026-11-27)


### ⚠ BREAKING CHANGES

* migration 0044 adds teams and renames access_roles to access_teams on connections and cloud credentials, in the API (/connections/access-teams, /cloud-credentials/access-teams) and in files for `ferryman apply`. Each role a list named becomes a team of that name with the users who held the role. Pausing, resuming, disabling, enabling, running, restarting, editing or deleting a pipeline, and canceling its run, now needs the use of both its connections: an API key that operates pipelines on a restricted connection must list that connection.
* migration 0043 moves each user's organization and role into the new memberships table and makes organization names unique in the deployment. Run the migration before starting this version. /me and POST /auth/login now return organizations, and null organization fields for a user in several organizations until POST /auth/organization chooses one. POST /users with an email that already has an account adds it to the organization instead of answering 409.

### Features

* add teams, which say who can use a connection and its pipelines ([0ed0d77](https://github.com/ferryman-data/ferryman/commit/0ed0d771d271dc4254081a52a1f5678761c9ee05))
* let a deployment hold several organizations ([0159372](https://github.com/ferryman-data/ferryman/commit/0159372896fdfcfd3d22e3e434380c1751f10e57))


### Design

* show only the organization, email and version at the sidebar's foot ([40b0a20](https://github.com/ferryman-data/ferryman/commit/40b0a202a3236134dffa7e1193c73fde02fbeeb4))

## [0.45.0](https://github.com/ferryman-data/ferryman/compare/v0.44.0...v0.45.0) (2026-11-26)


### ⚠ BREAKING CHANGES

* migration 0042 adds pipelines.schedule_since; run alembic upgrade head.

### Features

* run a pipeline at set times of day ([3312179](https://github.com/ferryman-data/ferryman/commit/3312179da9078387a408b4fb39b718da40064fa3)), closes [#430](https://github.com/ferryman-data/ferryman/issues/430)

## [0.44.0](https://github.com/ferryman-data/ferryman/compare/v0.43.0...v0.44.0) (2026-11-26)


### Features

* make the seed script's member account optional ([b93bfed](https://github.com/ferryman-data/ferryman/commit/b93bfedd2b0792899bf4937ea228e5a9a289e61d)), closes [#305](https://github.com/ferryman-data/ferryman/issues/305)
* publish the images for arm64 as well as amd64 ([62ddfa1](https://github.com/ferryman-data/ferryman/commit/62ddfa12359c0c9d2f536d3151d2e2f0a1811c96)), closes [#306](https://github.com/ferryman-data/ferryman/issues/306)

## [0.43.0](https://github.com/ferryman-data/ferryman/compare/v0.42.0...v0.43.0) (2026-11-26)


### Features

* open in the system's light or dark theme ([0ccd99f](https://github.com/ferryman-data/ferryman/commit/0ccd99f413b1b99a9263d0a8df3dac532a8a6e41))


### Design

* fill the light theme's chosen states with the brand's lime ([9ebe739](https://github.com/ferryman-data/ferryman/commit/9ebe73959966bf47f593af4c5baafd2371a5f6bc))
* lighten the dark theme's secondary and muted text ([53237df](https://github.com/ferryman-data/ferryman/commit/53237df38f706bcc91eefc487a4986814ea5aa12))
* show a status as a tinted pill ([40716a7](https://github.com/ferryman-data/ferryman/commit/40716a70cb6897141dba2aebb54c25510099ac58))
* tell the light theme's success from its accent, and its failure from its warning ([5bdf448](https://github.com/ferryman-data/ferryman/commit/5bdf448e4c4ca38fbc576448018dcaa3d40211ca))

## [0.42.0](https://github.com/ferryman-data/ferryman/compare/v0.41.0...v0.42.0) (2026-11-25)


### ⚠ BREAKING CHANGES

* a PostgreSQL connection that reaches Ferryman's own database server by another address or port, or a physical replica or restored copy of that server, is now refused (CONFIG_ERROR) as the server's own address always was; a destination there still needs FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION=true and another schema. Each PostgreSQL connection now takes pg_advisory_xact_lock for a moment (a role denied EXECUTE on it is refused) and opens a short connection to the control-plane database, so the API and workers fail a connect while that database is unreachable.

### Bug fixes

* keep connections off Ferryman's own server by any route, and off its replicas ([1d62279](https://github.com/ferryman-data/ferryman/commit/1d62279d5c90860069c07dbd9badd264655a819f)), closes [#336](https://github.com/ferryman-data/ferryman/issues/336)

## [0.41.0](https://github.com/ferryman-data/ferryman/compare/v0.40.1...v0.41.0) (2026-11-25)


### ⚠ BREAKING CHANGES

* a deployment whose FERRYMAN_API_SESSION_SECRET or FERRYMAN_SECRET_KEY is the value in the repository's docker-compose.yml no longer starts. Set a private session secret. For the key, put a new one first in FERRYMAN_SECRET_KEY, start with FERRYMAN_ALLOW_PUBLISHED_SECRETS=true, run ferryman-rotate-secrets, then remove the old key and the setting.

### Bug fixes

* refuse a schedule interval shorter than a minute ([716cbe5](https://github.com/ferryman-data/ferryman/commit/716cbe54ccb61222ec3be8f6d25792ac43f53369)), closes [#516](https://github.com/ferryman-data/ferryman/issues/516)
* refuse an edit that would move a pipeline's route ([1006189](https://github.com/ferryman-data/ferryman/commit/1006189cc616603dd546356e9e2ddec5edcdc17b)), closes [#512](https://github.com/ferryman-data/ferryman/issues/512)
* refuse the development stack's committed session secret and encryption key ([c925b53](https://github.com/ferryman-data/ferryman/commit/c925b53bb5106ef988d4c9546a47c5eb24eab0ec))
* serve the API docs pages' scripts, fonts and icon from the API itself ([7aa7295](https://github.com/ferryman-data/ferryman/commit/7aa729581fd49b523f2435a1e4aee817ca4b59f7)), closes [#510](https://github.com/ferryman-data/ferryman/issues/510)


### Design

* set only a Data flow figure's numbers in mono, and show a pipeline's lineage columns as tags ([94db9fc](https://github.com/ferryman-data/ferryman/commit/94db9fc0ae0de52733874beccbef5fe915e2a9b2)), closes [#517](https://github.com/ferryman-data/ferryman/issues/517)

## [0.40.1](https://github.com/ferryman-data/ferryman/compare/v0.40.0...v0.40.1) (2026-11-25)


### Bug fixes

* answer a NUL in a pipeline or audit filter with a 422, not a 500 ([6bcc5b0](https://github.com/ferryman-data/ferryman/commit/6bcc5b090c0898e1505cf8a9f0fdd0be29ba749a)), closes [#511](https://github.com/ferryman-data/ferryman/issues/511)
* bound the read options a stream's schema is asked with ([0c0cc8e](https://github.com/ferryman-data/ferryman/commit/0c0cc8e888d43b930194dc6bc73299b211f3b78d))
* give every tick of the run timing chart its own label ([01d1e84](https://github.com/ferryman-data/ferryman/commit/01d1e84efe74dfd7a062b239d62e51168dc69193))
* refuse a cloud account, region or identity setting that ends in a newline ([e96df79](https://github.com/ferryman-data/ferryman/commit/e96df798f908141fc710c5819f459766212246dd))
* refuse a single sign-on email whose email_verified claim is the string "false" ([3b8ae4f](https://github.com/ferryman-data/ferryman/commit/3b8ae4f294a65b030c5e72e761ae92e1fab42770))
* say why Save name is disabled, and mark the organization's name required ([07ba196](https://github.com/ferryman-data/ferryman/commit/07ba196754050b4346deada7d806c5a043618a09))


### Design

* show the Catalog's count of schemas written as a skeleton while it loads ([33903cb](https://github.com/ferryman-data/ferryman/commit/33903cb495d5b33eee5388573d124cde5f2b6e9e))

## [0.40.0](https://github.com/ferryman-data/ferryman/compare/v0.39.3...v0.40.0) (2026-11-25)


### Features

* read folders of files and Delta tables from Amazon S3 ([445baa2](https://github.com/ferryman-data/ferryman/commit/445baa25c6b18e9ccfa5367f9e6a320840373f13))


### Bug fixes

* open the S3 Delta table a folder names, and say what blocks a sign-in ([376385a](https://github.com/ferryman-data/ferryman/commit/376385adfc2e7e24f6e4d3d9ec6fa5a6fb6532c6))
* read a Delta table on S3 with the keys as renewed ([47d3929](https://github.com/ferryman-data/ferryman/commit/47d39294987e9c251dc23272829eea8431f3004e))
* refuse an S3 access key ID that isn't one, without naming it ([9f4ab47](https://github.com/ferryman-data/ferryman/commit/9f4ab4713864b1213ab60da8cec524a872f3e82b))


### Chores

* release 0.40.0 ([e9f0b5e](https://github.com/ferryman-data/ferryman/commit/e9f0b5e9b9bef0466faa1ec1a871b3d5485a1007))

## [0.39.3](https://github.com/ferryman-data/ferryman/compare/v0.39.2...v0.39.3) (2026-11-24)


### Performance

* make the chart axis's date formats once ([f1bb462](https://github.com/ferryman-data/ferryman/commit/f1bb462e4af31e432916372722d9a2e0749ae150))


### Design

* quieter navy behind the app's pages, sage crest on sign-in ([ebc5a51](https://github.com/ferryman-data/ferryman/commit/ebc5a513e6f48b0f09026134ec3ed01913293af0))

## [0.39.2](https://github.com/ferryman-data/ferryman/compare/v0.39.1...v0.39.2) (2026-11-24)


### Bug fixes

* smooth sidebar fold on a pipeline's page ([216eb2d](https://github.com/ferryman-data/ferryman/commit/216eb2d4ef18638b01766a4fae62a9e3b66d1bc0))


### Design

* water that reads as water behind sign-in and the app ([1ed3c9c](https://github.com/ferryman-data/ferryman/commit/1ed3c9c83bbcab4a6e095afd07e5dc0d8e52b040))

## [0.39.1](https://github.com/ferryman-data/ferryman/compare/v0.39.0...v0.39.1) (2026-11-24)


### Design

* connection forms are rows of two, each field sized for what it holds ([f46575b](https://github.com/ferryman-data/ferryman/commit/f46575bf2f0ce1c50052215bc59369601a97498d))
* the sign-in page's warning is the app's notice, not a box with a colored edge ([543bade](https://github.com/ferryman-data/ferryman/commit/543bade8438b85c403feba51ca588667d2fa85e8))

## [0.39.0](https://github.com/ferryman-data/ferryman/compare/v0.38.0...v0.39.0) (2026-11-23)


### Features

* an API key may go on using a connection it creates or restricts ([36f22f5](https://github.com/ferryman-data/ferryman/commit/36f22f5400e3569ab82f551bf7e3920e23e7ae26))
* ferryman apply makes a deployment as the files have it ([#425](https://github.com/ferryman-data/ferryman/issues/425)) ([0a35ea6](https://github.com/ferryman-data/ferryman/commit/0a35ea68a0a93b72ebb9148da150bcadf3063214))


### Bug fixes

* a key's list of connections is changed under its lock, and rotation drops what its new maker cannot use ([afb1610](https://github.com/ferryman-data/ferryman/commit/afb1610fb231bbe77af46b0d739a77f909d6ba30))
* a rotation locks its key and a connection's delete locks the connection first ([24755b3](https://github.com/ferryman-data/ferryman/commit/24755b3a419341d4695902219556cb2d278f9429))
* apply counts a pipeline it did not replace on the connection it still runs through ([9446578](https://github.com/ferryman-data/ferryman/commit/9446578297580f7ef0eae09b768ff0410d295e32))
* apply does not replace a stopped pipeline with a key that could not stop it again ([83d44ac](https://github.com/ferryman-data/ferryman/commit/83d44ac0bed7abe72f944ff47f11999e03425531))
* apply does not take a pipeline through active on a connection that was not changed ([695052b](https://github.com/ferryman-data/ferryman/commit/695052b224bc912c02169140498bf96cf9d431dc))
* apply makes a connection active only after its pipelines are changed ([91ec86c](https://github.com/ferryman-data/ferryman/commit/91ec86c4baa4ce76e70b9324603908f1378d9efb))
* apply makes no connection active while its pipeline's other connection failed to change ([0d20818](https://github.com/ferryman-data/ferryman/commit/0d20818898068855afad1cfbc4ca5c43b51dad0e))
* apply pauses a disabled connection at once, never leaving it active meanwhile ([e07fca5](https://github.com/ferryman-data/ferryman/commit/e07fca5a7e4ba958e3c830d807dd1b492dab04ba))
* apply prunes and replaces only what its plan showed could be, and stops a pipeline the second plan faults ([921549f](https://github.com/ferryman-data/ferryman/commit/921549f38f97cdcc546c68ce5cc7d99467a32705))
* apply replaces a stopped pipeline only when its document says its status ([7804ed6](https://github.com/ferryman-data/ferryman/commit/7804ed61969ca26ab29d2b9cb50055ec44c2c069))
* apply replaces only what its plan showed, and pauses a connection it cannot yet disable ([d71f24b](https://github.com/ferryman-data/ferryman/commit/d71f24b9188c0cb0c4a47f98414f7abf51313551))
* apply stops what the files stop first, and makes no connection active while a pipeline on it failed to change ([1954d87](https://github.com/ferryman-data/ferryman/commit/1954d8702689586a77f8bed3df8843b8193778f9))
* apply waits to stop a pipeline it has just made, and says so when it cannot ([e0a5248](https://github.com/ferryman-data/ferryman/commit/e0a5248852102140c12d9c4f335a24feedc016a7))

## [0.38.0](https://github.com/ferryman-data/ferryman/compare/v0.37.0...v0.38.0) (2026-11-23)


### Features

* ferryman plan says what a set of files would change ([#425](https://github.com/ferryman-data/ferryman/issues/425)) ([3e7f747](https://github.com/ferryman-data/ferryman/commit/3e7f7479ea68aa3999a46c0e7d3df968c405ddbf))
* pre-flight takes the pipeline its settings are for ([6639989](https://github.com/ferryman-data/ferryman/commit/663998966b49631a4a6832d1f3c4106ecf7d9eb1))


### Bug fixes

* a file's date is the text it was written as, and a read option written as null is not one left out ([9aea8e4](https://github.com/ferryman-data/ferryman/commit/9aea8e422ce00c86671a5a8783a7f27b2f2be26a))
* a file's infinite or not-a-number value is refused ([5a75c43](https://github.com/ferryman-data/ferryman/commit/5a75c43140be34b5720552341cd629f8be26e8a6))
* a file's read options must be a mapping and its namespace a string ([d895ae8](https://github.com/ferryman-data/ferryman/commit/d895ae89078de6512d2f4c9578b0385f84d83d4b))
* a plan asks about a null schedule setting and holds off a pipeline on a connection whose roles change ([f77f06c](https://github.com/ferryman-data/ferryman/commit/f77f06cddf2ff2ada64d65b7478633ad2306f4de))
* a plan checks an edit as the API would save it ([b2eaa41](https://github.com/ferryman-data/ferryman/commit/b2eaa419cf12c07896e39be5c11efbfa29416190))
* a plan compares sets as sets and sends no null read setting ([0c6a47d](https://github.com/ferryman-data/ferryman/commit/0c6a47d24cf4cf510649f219006b87d60d590d26))
* a plan compares values as the API reads them and strikes each line of a secret ([4a7c2fc](https://github.com/ferryman-data/ferryman/commit/4a7c2fc06e7b535395320d718e791ed4916186a9))
* a plan's request and its comparison agree, and a replacement is compared as made anew ([25ebaa8](https://github.com/ferryman-data/ferryman/commit/25ebaa8fdc5b883eff8fa3cf6dcc2b207895ea77))
* empty read options written where none are stored are not planned as unchanged ([c4307ce](https://github.com/ferryman-data/ferryman/commit/c4307ced1d6527ec02bdd62d9287c7fd2aa87a20))
* whether a plan sends a secret again goes by the API's own equality ([bb7d034](https://github.com/ferryman-data/ferryman/commit/bb7d034d7cadff22ae2099e78e4889ad1cb2741c))

## [0.37.0](https://github.com/ferryman-data/ferryman/compare/v0.36.1...v0.37.0) (2026-11-23)


### Features

* a deployment's connections and pipelines are exported as files ([#425](https://github.com/ferryman-data/ferryman/issues/425)) ([a1d347e](https://github.com/ferryman-data/ferryman/commit/a1d347e44e0932e7fdfb0d9e507d01d3b11c3b7c))


### Bug fixes

* a built-in YAML tag on a value it can't read is not valid YAML, not a traceback ([04eb35d](https://github.com/ferryman-data/ferryman/commit/04eb35d05e94a2be3c6ee480209246ae69a9070e))
* a key written twice in a file is told by its line, not its name ([9d1ecd6](https://github.com/ferryman-data/ferryman/commit/9d1ecd6d2d8dff7911c0a56f4f2e7359e62e9688))
* a name Windows keeps for a device is never an exported file's name ([a596f5b](https://github.com/ferryman-data/ferryman/commit/a596f5bcf416e548ab2689d51a51d2e1342239a4))
* a plain exported file name is never another object's marked one ([bfe01cb](https://github.com/ferryman-data/ferryman/commit/bfe01cbdbe118ce683e3d43f178097a715566571))
* a YAML error in a file says its kind and line, never PyYAML's words ([4f4740c](https://github.com/ferryman-data/ferryman/commit/4f4740c66ac5753851668d2a4b807bfb27359d55))
* an error reaching the API never says the key ([77bee27](https://github.com/ferryman-data/ferryman/commit/77bee27bfee8d21e1eadb58287dd92fc16cd3c20))
* an export stops when a connection was renamed while it read the deployment ([3cd728f](https://github.com/ferryman-data/ferryman/commit/3cd728f96a02fefc2041f500e5efaad73614a6a1))
* an exported file's name is worked out from its object's name alone ([3caa777](https://github.com/ferryman-data/ferryman/commit/3caa777dbda749f874b3adc89f3ea68674e7f0bd))
* an exported file's name never begins with a Windows device and a dot ([ae89bf8](https://github.com/ferryman-data/ferryman/commit/ae89bf8a60dd1279cb0adc3fc7db3cd6d7a4bf36))
* an exported pipeline's connection is found by its id among those read ([41b0733](https://github.com/ferryman-data/ferryman/commit/41b07331d5b13a7869ef1ec0a1fe0698fad37a57))
* an exported secret's variable is named from its own connection alone ([25308db](https://github.com/ferryman-data/ferryman/commit/25308db97758b72c1ca68020488f6534b928e641))
* an exported secret's variable is worked out from its own pair, with no other in sight ([a0bc9cf](https://github.com/ferryman-data/ferryman/commit/a0bc9cf24a3ab6759e6e4d11fbe858120ad04fe9))
* the mark on an exported secret's variable is sixteen digits ([d493e8c](https://github.com/ferryman-data/ferryman/commit/d493e8cf7381277f477eab21a637f0d5a2363785))

## [0.36.1](https://github.com/ferryman-data/ferryman/compare/v0.36.0...v0.36.1) (2026-11-23)


### Bug fixes

* a SQL Server destination missing only UPDATE or DELETE is warned, not refused ([f5ec762](https://github.com/ferryman-data/ferryman/commit/f5ec7622caecd31402d9e05d3659b793b0fa8537))
* Test's warning speaks of no save, and the guide says which missing rights fail it ([ee7a9a1](https://github.com/ferryman-data/ferryman/commit/ee7a9a1e8d1174c9d340569d3d4b268333f744af))
* the warning says UPDATE is also needed when a column is rebuilt ([10f46b1](https://github.com/ferryman-data/ferryman/commit/10f46b1e5957673a2b00777f8cd8f59a84a97f09))

## [0.36.0](https://github.com/ferryman-data/ferryman/compare/v0.35.0...v0.36.0) (2026-11-23)


### Features

* a saved connection's check stays on screen, saying it saved, until it is closed ([2ffa044](https://github.com/ferryman-data/ferryman/commit/2ffa04476bdcd48d44f83e40ec51a3103ffdb2b0))


### Bug fixes

* an error inside a catalog card no longer sits against the card's edge ([aa293f4](https://github.com/ferryman-data/ferryman/commit/aa293f4e38c50025d86b7e02d75d4050cee2f5f6))
* the saved dialog takes the focus when the button that saved is gone ([2e7b668](https://github.com/ferryman-data/ferryman/commit/2e7b668dcd5d317eecd722adb8467cd7e10b2c5b))

## [0.35.0](https://github.com/ferryman-data/ferryman/compare/v0.34.2...v0.35.0) (2026-11-23)


### ⚠ BREAKING CHANGES

* a run's waiting_on.limit is null unless its reason is limit; read waiting_on.reason for why a queued run waits.
* migration 0041 adds connections.status; run alembic upgrade head.
* POST /connections/{id}/test answers ok: false, with the checks it made, for a connection that connects but whose credentials lack a right; it answered ok: true. Read its checks for which one.
* a SQL Server or Azure SQL destination's user needs SELECT, INSERT, UPDATE and DELETE on its schema, beside CREATE TABLE and ALTER: without them the connection's check fails when it is next edited or tested. A destination without SELECT or INSERT could not write before either; one missing only a right its pipelines never use (DELETE, for APPEND with IGNORE) wrote before and now fails the check, so grant all four before upgrading.

### Features

* a connection has a status of its own ([f2617ee](https://github.com/ferryman-data/ferryman/commit/f2617ee89c0487cd1875cd11e869c62734a21545))
* a held connection takes no manual run, a disabled one no new pipeline ([c374736](https://github.com/ferryman-data/ferryman/commit/c374736fc66ef3d6710bff4f41bbf4a81b6b9d23))
* a pipeline says which connection holds it, and a queued run why it waits ([d70a45b](https://github.com/ferryman-data/ferryman/commit/d70a45b579f9a3e169c13195872b01be366aab44))
* check a connection before it is saved, and Test runs the same checks ([0fc596e](https://github.com/ferryman-data/ferryman/commit/0fc596e230e7ed441fe4e9a2ea96155647f33bf8))
* no SLA alert for a pipeline a paused or disabled connection holds ([5156daa](https://github.com/ferryman-data/ferryman/commit/5156daa96c0fa9dd17346d8c81b863ad6c92b421))
* nothing is queued or claimed through a paused or disabled connection ([abdb058](https://github.com/ferryman-data/ferryman/commit/abdb0580dd76404c6fd5fe823d6dca25d6cf8bb0))
* pause, resume, disable and enable a connection in the app ([46b2bde](https://github.com/ferryman-data/ferryman/commit/46b2bde0dfe46e641f772e712b9d6613bf4a4c7d))
* pause, resume, disable and enable a connection through the API ([6baa6a6](https://github.com/ferryman-data/ferryman/commit/6baa6a6dff70f8b12adbb71c3024dcea4cfa3c93))
* Postgres says what a connection's credentials may do, without trying it ([d6195ba](https://github.com/ferryman-data/ferryman/commit/d6195bac9b8573fc0061e746e34aa9815e486998))
* SQL Server says what a connection's credentials may do; Snowflake and Delta say what they can't ask ([98e155c](https://github.com/ferryman-data/ferryman/commit/98e155c34e4507754ebf3ed5cb8acff772797eaf))
* the app checks a connection before it creates or edits it ([0885d92](https://github.com/ferryman-data/ferryman/commit/0885d92f5b5c32cd3046c519248619050f644cac))


### Bug fixes

* a connection's state and its actions are on its edit page too ([b183410](https://github.com/ferryman-data/ferryman/commit/b1834103c5928ddcc14595f22237af9928277af7))
* a delete cancels the runs a held connection holds before it touches the destination ([193e7cd](https://github.com/ferryman-data/ferryman/commit/193e7cdfccf4d466d50202aed167cc511e9ec275))
* a failed run on a held connection says its retry waits, and SQL Server's check asks what is readable ([5342263](https://github.com/ferryman-data/ferryman/commit/534226381c2030dd1314efc8c6498daa6ed0bfae))
* a PostgreSQL source granted some columns of a table may read it ([1f3cb3b](https://github.com/ferryman-data/ferryman/commit/1f3cb3b3e206bb3e8ed5a99473884d76dbe5979f))
* Run now is refused by a pause that lands while it is being queued ([6a91551](https://github.com/ferryman-data/ferryman/commit/6a91551b28a9f3f9b9326410b25229f1c5982f1c))
* SQL Server's check counts column grants, and asks a destination for the rights to write ([2789635](https://github.com/ferryman-data/ferryman/commit/2789635693452d5c8aac7704e8c1166f86ff3a45))
* SQL Server's source check asks each table it sees, not only the schema ([dbf70b2](https://github.com/ferryman-data/ferryman/commit/dbf70b204835d3856b8b63cad3a9c6dd10af0a2a))
* the check dialog's row styles no longer reach the column table's Key and Copy cells ([bc51168](https://github.com/ferryman-data/ferryman/commit/bc51168c2335350f1ffa9f2a1a84879fb84b0d71))
* the data flow says a pipeline's own pause before its connection's disabling ([724c649](https://github.com/ferryman-data/ferryman/commit/724c6492c284e7a766e9e4e66e698aa3089002a8))
* the scheduler's insert itself refuses a pipeline whose connection is held ([b7637ad](https://github.com/ferryman-data/ferryman/commit/b7637ad16e0a67d2f62dece6d5edccf93fe335dd))
* two connections of one pipeline resumed at once still start its SLA afresh ([0c94e86](https://github.com/ferryman-data/ferryman/commit/0c94e86d066c28cdf1a2674232cabf3e1f16ae15))

## [0.34.2](https://github.com/ferryman-data/ferryman/compare/v0.34.1...v0.34.2) (2026-11-22)

**Treat this as a breaking upgrade, whatever its number says.** It carries a migration and a setting the API must now be given. Before starting 0.34.2, run `alembic upgrade head` and give the API the two settings named below; to go back to 0.34.1, run `alembic downgrade 0039` first. It has a patch number by mistake: release-please left three of its commits out of its count, the two with a breaking change among them, and it was merged as it stood.

### ⚠ BREAKING CHANGES

* migration 0040 adds pipeline_runs.releasing_until, pipeline_runs.releasing_token and an index; run alembic upgrade head.
* the API now reads FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS; where it is set for the workers and the scheduler, set it for the API too, with FERRYMAN_WORKER_HEARTBEAT_SECONDS beside it.

### Bug fixes

* a canceled or timed-out run keeps its place under a limit until its worker lets go ([2e51270](https://github.com/ferryman-data/ferryman/commit/2e512701ff385aeb874d8bf69fb124952855e7e7))
* a hold on a place under a limit is its own claim's, and outlives a delete ([12e896a](https://github.com/ferryman-data/ferryman/commit/12e896a90b0b10f6119519318ebed37aa2f783c5))
* a run still letting go of its place counts against its connections' limits ([2e3b7bb](https://github.com/ferryman-data/ferryman/commit/2e3b7bb88b8a96fad5a2de38114de147fc653f0b))
* an execution runs only under the claim its worker took, and a stopped worker's canceled run lets go ([971f453](https://github.com/ferryman-data/ferryman/commit/971f45374ea646a0a329a879d67c714ddec2c7db))
* only a delete waits for a canceled run to let go, not a restart ([25aefcb](https://github.com/ferryman-data/ferryman/commit/25aefcb26af33ef6de508ed88275db881842abb5))

## [0.34.1](https://github.com/ferryman-data/ferryman/compare/v0.34.0...v0.34.1) (2026-11-22)


### Bug fixes

* a connection's name keeps its place beside its tags in the list ([3ed792e](https://github.com/ferryman-data/ferryman/commit/3ed792e5982a85e5ec6934b86e6ecf46784c23f2))

## [0.34.0](https://github.com/ferryman-data/ferryman/compare/v0.33.1...v0.34.0) (2026-11-22)


### Bug fixes

* an unreadable run limit is forgotten once the connector is chosen again ([b8da7e6](https://github.com/ferryman-data/ferryman/commit/b8da7e607c0e5b05867a3af9a127e3be386c681b))


### Chores

* release 0.34.0 ([005e4da](https://github.com/ferryman-data/ferryman/commit/005e4dae7e3200e7af2ae48061860d8475ae9cae))

## [0.33.1](https://github.com/ferryman-data/ferryman/compare/v0.33.0...v0.33.1) (2026-11-22)

This release carries a feature and a migration under a patch number, by mistake: its release was merged while it was being rewritten as 0.34.0. Upgrading to it needs `alembic upgrade head`. 0.34.0 follows it so the version says what changed.

### ⚠ BREAKING CHANGES

* migration 0039 adds connections.max_concurrent_runs and an index on pipeline_runs; run alembic upgrade head.

### Features

* a connection can hold a limit on runs at once ([9718ea8](https://github.com/ferryman-data/ferryman/commit/9718ea87df7dba3c8b1abcb559cfbe00e27abd1e))
* set a connection's run limit in the app, and show what a queued run waits on ([987cbd1](https://github.com/ferryman-data/ferryman/commit/987cbd1ddff582beae8567e6205ea725b5c410fa))
* set a connection's run limit through the API, and name it on a waiting run ([f75ee65](https://github.com/ferryman-data/ferryman/commit/f75ee65fee7661a63bc8952d9f923391872db6e5))
* the queue-age gauge leaves out runs a connection's limit holds ([f05aef2](https://github.com/ferryman-data/ferryman/commit/f05aef2923b6adbf046b5b356d86fc0cbd01717f))
* work out which queued runs a connection's limit lets start ([95ff6ee](https://github.com/ferryman-data/ferryman/commit/95ff6ee02ce978d0880c95f609710fe82bb55e6c))
* workers hold no more runs through a connection than its limit ([1e73072](https://github.com/ferryman-data/ferryman/commit/1e730729fcae4329d7c3fdf187823d167901c3df))


### Bug fixes

* a claim follows a connection's limit as it is once the claim holds the lock ([bff5150](https://github.com/ferryman-data/ferryman/commit/bff51509c067b1da3da306fd66af2fd3edd356ae))
* a connection save takes the limit lock before it touches a run ([894106d](https://github.com/ferryman-data/ferryman/commit/894106dec0314e11984bac8b27efa0e2666edbc9))
* bring the web image's nginx up to its fixes ([e6a13cc](https://github.com/ferryman-data/ferryman/commit/e6a13cc805289a66cf916f3d9599cf2276d203d2))
* build the release's web image with that day's package fixes ([207f07f](https://github.com/ferryman-data/ferryman/commit/207f07ffc5689122a59a7d78df0ca702c82ad7aa))
* say a connection's limit is the most first runs at a time, not how many run ([4442076](https://github.com/ferryman-data/ferryman/commit/44420769e76232fac794d1ebe31b6bd574924957))
* the connection edit page's skeleton has the form's eight fields ([2cc3946](https://github.com/ferryman-data/ferryman/commit/2cc39467f5b0f5d2572ff1025d2856e68704416d))

## [0.33.0](https://github.com/ferryman-data/ferryman/compare/v0.32.2...v0.33.0) (2026-11-22)


### Features

* create pipelines for several tables of a source at once ([058f4aa](https://github.com/ferryman-data/ferryman/commit/058f4aa5f38ecb7bb4c7d944fbc36e72af7cf0d8)), closes [#426](https://github.com/ferryman-data/ferryman/issues/426)


### Bug fixes

* a way back from a pass that made nothing, and no columns from a route left ([d74e3a3](https://github.com/ferryman-data/ferryman/commit/d74e3a366dd826255459faabda7b54496842a30a))
* answer the eighth review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([027c3c8](https://github.com/ferryman-data/ferryman/commit/027c3c856e791ad5e3598b899b0aeb6112c3ddef))
* answer the eleventh review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([f4427d5](https://github.com/ferryman-data/ferryman/commit/f4427d50554db38ee35638b4d4d61a0383be9159))
* answer the fifth review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([9b9bdca](https://github.com/ferryman-data/ferryman/commit/9b9bdca9af72e96873f2ecc0a55480aa7fd97da8))
* answer the fourth review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([93996e3](https://github.com/ferryman-data/ferryman/commit/93996e3fc2869f450fd44960fb8c2eb7620e9627))
* answer the review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([a0239e0](https://github.com/ferryman-data/ferryman/commit/a0239e0644c42d2d0b228c5da73301644f59e03a))
* answer the second review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([f174b55](https://github.com/ferryman-data/ferryman/commit/f174b55105a652c0c0cc3d2880e4dd3a6ba56c71))
* answer the third review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([60c9316](https://github.com/ferryman-data/ferryman/commit/60c931687557080b6d713afbfea15fee3556be57))
* compare the data loss accepted when looking for a lost create ([16b1004](https://github.com/ferryman-data/ferryman/commit/16b10045ca553fac26ae4e0a0af12926cd02d33c))
* finish the answer to the third review of [#469](https://github.com/ferryman-data/ferryman/issues/469) ([098a17e](https://github.com/ferryman-data/ferryman/commit/098a17eaec519ac9ba1373181cff76886d13eb1a))
* judge a pipeline's name and its target table as they are sent ([fc264a8](https://github.com/ferryman-data/ferryman/commit/fc264a8a41ad0cc0367d9a6fbd9025e6518a151f))
* never default a target onto a source table that isn't ticked ([836cd9b](https://github.com/ferryman-data/ferryman/commit/836cd9b257f78a3a356a49c9bb4afd1a57a32926))
* offer a namespace's create again after the destination changes ([3c4f5ae](https://github.com/ferryman-data/ferryman/commit/3c4f5ae160de89669b1953374f31ba2a18112691))

## [0.32.2](https://github.com/ferryman-data/ferryman/compare/v0.32.1...v0.32.2) (2026-11-21)


### Design

* Data flow boxes stand off their canvas, paused ones dashed ([089758b](https://github.com/ferryman-data/ferryman/commit/089758be26bfd020632a7ee46ee7aaa48948b5ef))
* Inter and Geist Mono, on a smaller type scale ([4d0177c](https://github.com/ferryman-data/ferryman/commit/4d0177c23b14e2e7e9ed07cd5638702262584e6d)), closes [#452](https://github.com/ferryman-data/ferryman/issues/452)
* smaller controls and rows, and no Compact toggle ([c43a54d](https://github.com/ferryman-data/ferryman/commit/c43a54d46e2352c2be9c3a1911dfd327f1a47379))

## [0.32.1](https://github.com/ferryman-data/ferryman/compare/v0.32.0...v0.32.1) (2026-11-21)


### Bug fixes

* **web:** clip an opening row's detail so its controls can't slide under the pointer ([1aea529](https://github.com/ferryman-data/ferryman/commit/1aea529cf8189a78ff5e5fe0daaaa7c1bec31249))

## [0.32.0](https://github.com/ferryman-data/ferryman/compare/v0.31.4...v0.32.0) (2026-11-21)


### ⚠ BREAKING CHANGES

* migration 0038 adds pipelines.lineage_columns and pipelines.columns_not_written; run it before starting the new version.
* **engine:** a table a pipeline with IGNORE or HARD_DELETE makes from now on has no _deleted_at column, so a query of it that filters on _deleted_at IS NULL fails; drop the filter for those tables. Tables that already exist keep the column.
* the Catalog needs pipelines:view as well as connections:use, so a custom role holding only connections:use no longer sees it. GET /connections/{id}/tables is removed, and GET /connections/{id}/table now needs pipelines:view and describes only a table a pipeline on that connection writes (404 otherwise).

### Features

* **engine:** add _deleted_at only for a pipeline that soft-deletes ([69df9c5](https://github.com/ferryman-data/ferryman/commit/69df9c5a2316f8e23de2848e5eb067e5f96cd3c5))
* let a pipeline opt in to _run_id and _first_seen_at ([7af550a](https://github.com/ferryman-data/ferryman/commit/7af550ae4e77e316589732d55bc62af491bd3c76))
* show only the tables pipelines write in the Catalog ([e925ff1](https://github.com/ferryman-data/ferryman/commit/e925ff1f2a853f8aaf2766c037c247b960591208))


### Bug fixes

* answer the review of the Catalog and curated columns ([9b48f57](https://github.com/ferryman-data/ferryman/commit/9b48f573031d4e334d0ac455865fb3280714010e))
* answer the second review of the Catalog and curated columns ([542aac5](https://github.com/ferryman-data/ferryman/commit/542aac527f60d09db6c054ed47161d486ec5d87b))

## [0.31.4](https://github.com/ferryman-data/ferryman/compare/v0.31.3...v0.31.4) (2026-11-20)


### Bug fixes

* **engine:** answer the review of the Snowflake destination ([16bc82c](https://github.com/ferryman-data/ferryman/commit/16bc82c9c738ad855601a3f1f8ff2e247807cf2b))
* **engine:** answer the second review of the Snowflake destination ([73a4680](https://github.com/ferryman-data/ferryman/commit/73a468031c38a5a2e44b9885becc32b96641cc3c))
* **engine:** answer the third review of the Snowflake destination ([c3206cb](https://github.com/ferryman-data/ferryman/commit/c3206cb2df6759a3998f429d4d63789a4c459bac))
* **engine:** keep an older worker's staging directory while its pipeline runs ([d0f3dc5](https://github.com/ferryman-data/ferryman/commit/d0f3dc5b8eef5cf7c9939ef30c21cc1b52c213cc))
* **engine:** read a Snowflake private key pasted without its markers in any format ([d3a04f0](https://github.com/ferryman-data/ferryman/commit/d3a04f09ee4db9d08c2fe2124d2466bc7c59d327))

## [0.31.3](https://github.com/ferryman-data/ferryman/compare/v0.31.2...v0.31.3) (2026-11-20)


### Design

* ask for the connections again when an empty Pipelines list is refreshed ([e140c89](https://github.com/ferryman-data/ferryman/commit/e140c890c066e089848481142b01972671f11938))
* confirm a change of role before saving it ([4350cb5](https://github.com/ferryman-data/ferryman/commit/4350cb5c9ccfd37537df53997ddffe27771d9186))
* give Overview a subtitle and head the Alerts page's channel list ([1e38bb0](https://github.com/ferryman-data/ferryman/commit/1e38bb04773c5e86e3bf80e480dbbe4183af04e7))
* give Refresh, Restart and Rotate an icon each ([f4eedcf](https://github.com/ferryman-data/ferryman/commit/f4eedcf249d9725f57e0458afc0b914fbb45ecfe))
* head the pipeline edit form's parts and pin its Save bar ([ecbffd0](https://github.com/ferryman-data/ferryman/commit/ecbffd0f29a86e5386868b13ae79884244c2f71b))
* make the forms' choices with a description option cards ([62bb823](https://github.com/ferryman-data/ferryman/commit/62bb8231c012ba2cd8e68c924a3e3fb657f05378))
* mark every required field with an asterisk ([4230691](https://github.com/ferryman-data/ferryman/commit/4230691c0abaf2e4b542db5787b815e6738684d2))
* name a connector by its display name alone in the picker ([34da2d3](https://github.com/ferryman-data/ferryman/commit/34da2d3a2390c0427be9016800cf46214becc9cd))
* name a hidden behavior option once in the reason it is hidden ([dda291b](https://github.com/ferryman-data/ferryman/commit/dda291b60de43c5d909f165681d4b49ec2bc27b6))
* name Edit and Run now on a pipeline's page ([a27428d](https://github.com/ferryman-data/ferryman/commit/a27428d01abafebf01337fb8b723f724d3c1ef55))
* name the wizard's steps, and put its submit and the pipeline's name first ([29b6a7c](https://github.com/ferryman-data/ferryman/commit/29b6a7c34d107d3ed898d386ca3add0a6ebec133))
* put the password rule under the password it describes ([7c0a8ba](https://github.com/ferryman-data/ferryman/commit/7c0a8ba09f78334044b1c0cdd4c416570922df89))
* say a run's time is its queue time when it never started ([157d173](https://github.com/ferryman-data/ferryman/commit/157d173ce6874f1c82df0e03e2f2bc2062bef555))
* say All in every list filter, and Email on the Users filter ([716d5d9](https://github.com/ferryman-data/ferryman/commit/716d5d95bdcd5d066ecf3dd968cac98466020344))
* say on the button why a connection in use can't be deleted ([7f0c25c](https://github.com/ferryman-data/ferryman/commit/7f0c25c25481b8f777aa7a5ffd4974be1cda9059))
* say the wizard's cursor and key are required to assistive tech ([ea2fdc1](https://github.com/ferryman-data/ferryman/commit/ea2fdc155692b728c9aa813007f541606347eb0c))
* say what an empty Pipelines list needs before a pipeline can be made ([29d44d6](https://github.com/ferryman-data/ferryman/commit/29d44d6f8cf26e8258e7f84278594c04d753c7f1))
* say why a submit is disabled, on a line under the buttons ([cf8e541](https://github.com/ferryman-data/ferryman/commit/cf8e5419ca5f9c9ab70b97a131ef771341bb0776))
* seat every page's title the same way ([8ebff39](https://github.com/ferryman-data/ferryman/commit/8ebff392068d36a095d62963d7febc5206fc7f10))
* set a tag that holds a word in the interface font ([1d958fb](https://github.com/ferryman-data/ferryman/commit/1d958fb8801c4cc6dd44bfbb0ce7f3ffcb7f3f36))
* show a duration's custom box only once Custom is chosen ([6084d84](https://github.com/ferryman-data/ferryman/commit/6084d8402b19a26a53adeaf7ccbd33f2f2e9d0e3))
* show dashes, not zeros, before a pipeline's first successful run ([9d9eb0b](https://github.com/ferryman-data/ferryman/commit/9d9eb0b745f9b70848f7b23bdec2bc2df45d3698))
* show no paging buttons on a single page of results ([d4f26cd](https://github.com/ferryman-data/ferryman/commit/d4f26cdd520df3bf318925965cb87c3c447931e7))
* show schedule types in words ([65f5ecb](https://github.com/ferryman-data/ferryman/commit/65f5ecbe14aa039fa7969b3af2f9eeeb20a092cb))
* word a restart a connection edit caused by the audit's own value ([bfda29d](https://github.com/ferryman-data/ferryman/commit/bfda29d03f0b75f011e176537439f37d598932c6))
* word the audit log's details ([14ce340](https://github.com/ferryman-data/ferryman/commit/14ce3404c423c786a36ef6638279809d5a4fab82))

## [0.31.2](https://github.com/ferryman-data/ferryman/compare/v0.31.1...v0.31.2) (2026-11-20)


### Bug fixes

* check a Postgres watermark apart from the read, and blame each failure right ([71dac03](https://github.com/ferryman-data/ferryman/commit/71dac03bb30932f6cd2e6dbc4586d55f4c5439ca)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* check SQL Server watermarks and capped positions against the declared type ([ec0e393](https://github.com/ferryman-data/ferryman/commit/ec0e393109f5f307486343e70d453068eec63809)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* compare a nested Delta key by its JSON text in a change read ([36abd49](https://github.com/ferryman-data/ferryman/commit/36abd4972270de6d942b42f6681dd255845ab11b)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* delete the old key when a Delta update changes a row's key ([5d084f8](https://github.com/ferryman-data/ferryman/commit/5d084f896daa156731b16b03cb2dec275c922c2b)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* keep a SQL Server cancel from crashing the worker ([084ee22](https://github.com/ferryman-data/ferryman/commit/084ee22ff6ce90a3790448d5acc3226eb820e7df)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* keep SQL Server's message, and the value in it, out of a stored traceback ([d69c3ca](https://github.com/ferryman-data/ferryman/commit/d69c3caa46336faa5a8b5dfc9e6cef41465ace67)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* let a cancel stop a Postgres read while its watermark is checked ([eef72de](https://github.com/ferryman-data/ferryman/commit/eef72ded1000b547e86a4ef0630c84d97bb7c13c)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* name no value when a Postgres read fails while planning its query ([23c0d13](https://github.com/ferryman-data/ferryman/commit/23c0d130b7424eec1e5aff11342626ddfe398b91)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* name the condition, never the value, when a source's read fails on a row ([f24cf7d](https://github.com/ferryman-data/ferryman/commit/f24cf7dd8687d4fc9aab3916e0d99d7223ad61cd)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)
* stop a run whose watermark its cursor column can't take, naming its kind ([c2a689e](https://github.com/ferryman-data/ferryman/commit/c2a689e25fed506d3a1a8f47778d4fbf454fafd6)), closes [#434](https://github.com/ferryman-data/ferryman/issues/434)

## [0.31.1](https://github.com/ferryman-data/ferryman/compare/v0.31.0...v0.31.1) (2026-11-20)


### Bug fixes

* a Postgres COPY failure names no column when more than one fits ([b01cdbd](https://github.com/ferryman-data/ferryman/commit/b01cdbdbd0c291e137379d0c6c6d887185c64cc5))
* a Postgres value that doesn't fit its column is named by its column, not its value ([2d0354e](https://github.com/ferryman-data/ferryman/commit/2d0354ec052b2c561a90ea79a9569fe3d4d00a79))
* answer the review of [#440](https://github.com/ferryman-data/ferryman/issues/440) ([7925dea](https://github.com/ferryman-data/ferryman/commit/7925dea668757b028903dd03532789e0fb3ea2f4))
* SQL Server stops on a NaN or infinite float, naming the column, instead of retrying ([a1b3a07](https://github.com/ferryman-data/ferryman/commit/a1b3a07f5abfcc3d419473f64dfa2aaaaf555ad0))

## [0.31.0](https://github.com/ferryman-data/ferryman/compare/v0.30.0...v0.31.0) (2026-11-19)


### ⚠ BREAKING CHANGES

* migration 0037 adds pipelines.sla_since. Pipelines resumed before the upgrade are measured as before until their next resume.
* migration 0036 adds pipelines.data_loss_acknowledged and pipelines.data_loss_unacknowledged. On a SQL Server destination table made before, a datetime2(6) column copied from a seven-digit source column is widened to datetime2(7) on its next run, and the rows read again are rewritten with every digit; a key column stays at six digits and is listed as a loss to accept. Existing pipelines with such columns are listed after their next run. GET /pipelines answers with the two new fields, and /pipelines/validate with data_loss.

### Features

* name the columns a destination holds less of, and record who accepts it ([c42682c](https://github.com/ferryman-data/ferryman/commit/c42682cc3c4837defd3a7a6791f7aa96ad19aebc))


### Bug fixes

* a Delta time keeps six digits, so a key written before stays that key ([6f203a4](https://github.com/ferryman-data/ferryman/commit/6f203a48edb10fa50f0aa0f042a5a96be04c5a85))
* a pipeline back from a pause has its SLA's time before it is late ([e9aed50](https://github.com/ferryman-data/ferryman/commit/e9aed50300402acd747bf22ba7efedd444dda750))
* an SLA alert is raised only on the pipeline as its check read it ([ffd6b26](https://github.com/ferryman-data/ferryman/commit/ffd6b26b875f4c75cdbc55c636f08cf9aafcaf0d))
* answer the review of [#438](https://github.com/ferryman-data/ferryman/issues/438) ([554184e](https://github.com/ferryman-data/ferryman/commit/554184e2376bf33fc8727ab52fbdd1202875774f))


### Design

* in-page notices take the toasts' look, filled with their tone ([4ca7a78](https://github.com/ferryman-data/ferryman/commit/4ca7a78b0374a323d922922bc52abb5952839905))

## [0.30.0](https://github.com/ferryman-data/ferryman/compare/v0.29.5...v0.30.0) (2026-11-19)


### Features

* sign in through an OpenID Connect provider ([0c37473](https://github.com/ferryman-data/ferryman/commit/0c37473ba37e631b5cef2ca54870c9017bdacc17)), closes [#422](https://github.com/ferryman-data/ferryman/issues/422)


### Bug fixes

* answer the review of [#436](https://github.com/ferryman-data/ferryman/issues/436) ([5c598bf](https://github.com/ferryman-data/ferryman/commit/5c598bff0f6666ceba4a0ef3c9779d433b4eddc3))
* the web image's access log leaves out the single sign-on callback's code and state ([fc388d2](https://github.com/ferryman-data/ferryman/commit/fc388d2786531c2ce3af8d4b41ab5cac4d750bf8))

## [0.29.5](https://github.com/ferryman-data/ferryman/compare/v0.29.4...v0.29.5) (2026-11-19)


### Bug fixes

* **web:** a toast waits while its Dismiss button has the focus ([156aa50](https://github.com/ferryman-data/ferryman/commit/156aa50b4b2b87dd6629eb1f42a09483973a5bc9))
* **web:** fields that act on Enter leave an input method's keys alone ([f776c29](https://github.com/ferryman-data/ferryman/commit/f776c296ea492538065591faa5fd14681c30ac2c))
* **web:** the phone and wide-column breakpoints are range queries ([78c067c](https://github.com/ferryman-data/ferryman/commit/78c067c107bfed472cff56d455ae76a38b5e89ab))
* **web:** the pipelines list fits at 1024 with a run in flight ([74fa83f](https://github.com/ferryman-data/ferryman/commit/74fa83f049699aac24980d95048f68913ac58dc5))
* **web:** the wizard is a form, so Enter moves it on ([5506fda](https://github.com/ferryman-data/ferryman/commit/5506fdac5d4b0cd55bf4be8859626621018ac83f))


### Design

* **web:** a deeper green for the light theme's wave line ([1b0e4be](https://github.com/ferryman-data/ferryman/commit/1b0e4beeda189ad3cd0e7b0d1f66fbaad2b1d4b1))
* **web:** a toast arrives over --dur-enter, as every arrival does ([dc7cacd](https://github.com/ferryman-data/ferryman/commit/dc7cacddacc02f3d1dc1d86f04d2a3e4dba493e9))
* **web:** edit pages load in their form's shape ([ed3ceb8](https://github.com/ferryman-data/ferryman/commit/ed3ceb851b44d6007a2468dd13bff794b33eaebf))

## [0.29.4](https://github.com/ferryman-data/ferryman/compare/v0.29.3...v0.29.4) (2026-11-18)


### Design

* **web:** the drawer slides in and out where it can be seen ([3b1865e](https://github.com/ferryman-data/ferryman/commit/3b1865e03a16a20557ad777833bf41ff95fbf087))
* **web:** the sidebar slides as it folds into its rail and back ([e95d881](https://github.com/ferryman-data/ferryman/commit/e95d881e7ba2f89a8b0fc02c4e67db395dd4fb45))

## [0.29.3](https://github.com/ferryman-data/ferryman/compare/v0.29.2...v0.29.3) (2026-11-18)


### Design

* **web:** anchor the sidebar handle's tooltip to the handle, and keep it out of print ([e51a8a0](https://github.com/ferryman-data/ferryman/commit/e51a8a049404968e86d6383d9e1fdfa02ec7d172))
* **web:** hide the sidebar's shell in print, in the rule that hides the sidebar ([2c39692](https://github.com/ferryman-data/ferryman/commit/2c39692ed849ab67eb84357ee605bbba0a179a70))
* **web:** keep the charts' loading words when the placeholder has no heading ([2af2284](https://github.com/ferryman-data/ferryman/commit/2af2284b9d3c688ee173d6d48faff18ed8a3a537))
* **web:** lift the sidebar off the dark page, and fold it from an edge handle ([3d2ca48](https://github.com/ferryman-data/ferryman/commit/3d2ca4813907610ed20bd7255039467232b8a325))
* **web:** loading bars on every metric card, an eighth Overview card, and the pipeline charts held in place ([ba02df9](https://github.com/ferryman-data/ferryman/commit/ba02df997c7d7d7c84efeab4016c0251e4a17678))
* **web:** size the chart placeholder's bars to the lines they stand for ([d280e5f](https://github.com/ferryman-data/ferryman/commit/d280e5faf03609995c9181f31ec5edd48b2e4587))

## [0.29.2](https://github.com/ferryman-data/ferryman/compare/v0.29.1...v0.29.2) (2026-11-18)


### Bug fixes

* **web:** breadcrumbs and pipeline cards wrap, and focus follows the Catalog pane ([bd3fcd2](https://github.com/ferryman-data/ferryman/commit/bd3fcd2ccae480e2a000d3392825f068002e0eb1))


### Design

* **web:** Data flow in the Harbor style ([959fc4a](https://github.com/ferryman-data/ferryman/commit/959fc4a29dd23297fb3808c64cbec7f5dd198e6c))
* **web:** the Catalog in the Harbor style ([c28431d](https://github.com/ferryman-data/ferryman/commit/c28431d6c31d01b7d6abd571b1433f83cc04f43c))

## [0.29.1](https://github.com/ferryman-data/ferryman/compare/v0.29.0...v0.29.1) (2026-11-17)


### Design

* **web:** a list's create button, Refresh and density sit in its card, with a footer ([8cca987](https://github.com/ferryman-data/ferryman/commit/8cca987cca279df8abdbfa4992f2b9372c6fb17b))
* **web:** finish the Harbor look on every page after a page-by-page check ([23bcac3](https://github.com/ferryman-data/ferryman/commit/23bcac309eb04b8af14cc632b64bde85940191b4))
* **web:** help under each field, outlined field errors, segmented choices and switch rows ([beef27a](https://github.com/ferryman-data/ferryman/commit/beef27a9a5866e735f6878bc8205979a73f05fa7))
* **web:** one secondary button, a spinner on busy buttons, and icons on toasts ([a49fd03](https://github.com/ferryman-data/ferryman/commit/a49fd0313edfc133409da27c279b1d7376841cd7))
* **web:** the Overview's figures are metric cards ([3fea81f](https://github.com/ferryman-data/ferryman/commit/3fea81f833bc3836cf893e936e9e7ec4d7e5cbec))

## [0.29.0](https://github.com/ferryman-data/ferryman/compare/v0.28.6...v0.29.0) (2026-11-17)


### Features

* **web:** each user chooses comfortable or compact table rows ([b280962](https://github.com/ferryman-data/ferryman/commit/b28096276576f0055a72c9f28a26e91d06690176))


### Bug fixes

* **web:** a slide interrupted by a new sort or page carries on from where it is drawn ([3d98d30](https://github.com/ferryman-data/ferryman/commit/3d98d30320c4fd97441c27ab96dca65e54108eda))


### Design

* **web:** rows slide to their new places when the pipelines list is re-sorted ([c0f5937](https://github.com/ferryman-data/ferryman/commit/c0f5937fb46a95a1d00a968070eb0b66c2fbc5d1))
* **web:** the sidebar's links fill, and the page's marker slides to the new link ([498c5e0](https://github.com/ferryman-data/ferryman/commit/498c5e0a63a0a5286a2c45847a6590c1183521da))

## [0.28.6](https://github.com/ferryman-data/ferryman/compare/v0.28.5...v0.28.6) (2026-11-17)


### Bug fixes

* a merged restart point keeps the latest stored type, and no two labels read alike ([27fc772](https://github.com/ferryman-data/ferryman/commit/27fc772a6fb434add6aee03ac24eb76c0749b57d))
* a restart point carries its watermark as text, and later_runs keeps its meaning ([2c98d91](https://github.com/ferryman-data/ferryman/commit/2c98d91777a7023d22e627ff3fe8104dee0fba6d))
* restart points are only runs stored as the latest checkpoint was ([aa08d85](https://github.com/ferryman-data/ferryman/commit/aa08d85d93f58207591aef607ac29039991edfdb))
* the restart dialog lists each watermark as stored, and nothing else ([7a63245](https://github.com/ferryman-data/ferryman/commit/7a63245141bc44e48e5a47d10afea9ecca753af7))

## [0.28.5](https://github.com/ferryman-data/ferryman/compare/v0.28.4...v0.28.5) (2026-11-17)


### Bug fixes

* a restart from a past run lists each watermark once ([b8c32a6](https://github.com/ferryman-data/ferryman/commit/b8c32a6000b062f80f96615a2e1b23beca242ec1))
* **web:** the restart dialog offers a past watermark, not a past run ([0f2efc0](https://github.com/ferryman-data/ferryman/commit/0f2efc05fa8d5e672cc7d94429c54997950defdd))

## [0.28.4](https://github.com/ferryman-data/ferryman/compare/v0.28.3...v0.28.4) (2026-11-16)


### Bug fixes

* **engine:** dropping a pipeline's SQL Server table gives up on a lock ([57a1ef0](https://github.com/ferryman-data/ferryman/commit/57a1ef0c10745b9aa4e4856634a0f169eecb186d))
* **engine:** the scheduler stops promptly between ticks ([a82c261](https://github.com/ferryman-data/ferryman/commit/a82c2610a112f38c016460af2da618ffa84fbcd9))
* **web:** a pipeline's run history says when it is being read again ([b05aaf0](https://github.com/ferryman-data/ferryman/commit/b05aaf0212483ca6877c81621536c4f07bc0e1bb))
* **web:** the API key form says which other boxes a tick moved ([b7b600c](https://github.com/ferryman-data/ferryman/commit/b7b600cd5d8126ea929e2cf6fc639e2f28bdeeef))

## [0.28.3](https://github.com/ferryman-data/ferryman/compare/v0.28.2...v0.28.3) (2026-11-16)


### Bug fixes

* **engine:** an alert whose delivery was deleted mid-send no longer breaks the dispatcher's pass ([ab19fac](https://github.com/ferryman-data/ferryman/commit/ab19facc3b7043da0e84214993d89c3cd4e5eea5)), closes [#299](https://github.com/ferryman-data/ferryman/issues/299)

## [0.28.2](https://github.com/ferryman-data/ferryman/compare/v0.28.1...v0.28.2) (2026-11-15)


### Bug fixes

* **web:** serve the app from nginx 1.30 ([01e3f05](https://github.com/ferryman-data/ferryman/commit/01e3f0556bd410cc8184c52b1158838d5887e5db))

## [0.28.1](https://github.com/ferryman-data/ferryman/compare/v0.28.0...v0.28.1) (2026-11-15)


### Design

* **web:** a faint green crest line on the app's waves ([8b3e8da](https://github.com/ferryman-data/ferryman/commit/8b3e8daab0561c04c46d15811754503a114506e2))
* **web:** darker waves on the light theme, and six text colors with them ([71f2385](https://github.com/ferryman-data/ferryman/commit/71f23850742ff73ac2644d4d11c9cc53198a2b4d))

## [0.28.0](https://github.com/ferryman-data/ferryman/compare/v0.27.2...v0.28.0) (2026-11-15)


### Features

* **web:** stack toasts, with a button to open them ([797e84c](https://github.com/ferryman-data/ferryman/commit/797e84c7b9d49bc9e9686d9120bd3c86e1233f37))


### Bug fixes

* **web:** announce a toast raised behind another, scroll an opened stack, and keep text contrast over the light theme's waves ([abdf725](https://github.com/ferryman-data/ferryman/commit/abdf725ad8cfee8edde4c39572416011d687112e))
* **web:** keep a focused Dismiss button in reach when a newer toast arrives, and scroll a long toast ([792f3e3](https://github.com/ferryman-data/ferryman/commit/792f3e3661c11fce00e5dfd9c600f4c6ad489994))
* **web:** keep an opened toast stack open while the focus moves between its buttons ([e2dd483](https://github.com/ferryman-data/ferryman/commit/e2dd483680143cc980608e4bf6486d46c8038015))


### Design

* **web:** a rounded sidebar, a step in from the window's edge ([6f3d21f](https://github.com/ferryman-data/ferryman/commit/6f3d21f908e522bb5426a4116df1ecf4b62f85db))
* **web:** still water behind the app's pages ([aff8829](https://github.com/ferryman-data/ferryman/commit/aff8829fcc3448d05d5e8a0ae2d46b9be34354bd))

## [0.27.2](https://github.com/ferryman-data/ferryman/compare/v0.27.1...v0.27.2) (2026-11-15)


### Bug fixes

* update six dependencies the image scan flagged ([3d4a53e](https://github.com/ferryman-data/ferryman/commit/3d4a53edb77c639ec80892ec2e01ae005a62aa05))
* **web:** bring the web image's system packages up to their fixes ([6ff350e](https://github.com/ferryman-data/ferryman/commit/6ff350e59a7b86f8edc2fce389d7abba25e2980e))
* **web:** place a list or tooltip again once a dialog or list has finished arriving ([8ffb93c](https://github.com/ferryman-data/ferryman/commit/8ffb93c8c53ebd203f3a4eaf925b44d4ec61a979))
* **web:** place a list or tooltip again when an arrival is canceled, too ([f523a54](https://github.com/ferryman-data/ferryman/commit/f523a546af7ae6ea5e5bc2446f0146ce76af56ae))


### Design

* **web:** dialogs, lists, pages and opened rows ease in ([52461b7](https://github.com/ferryman-data/ferryman/commit/52461b7bf1d95619930a52f08ef5ad3b48f5459a))

## [0.27.1](https://github.com/ferryman-data/ferryman/compare/v0.27.0...v0.27.1) (2026-11-14)


### Bug fixes

* **web:** sort a pipeline's settings into three groups, so a long column name no longer overflows ([ba177d2](https://github.com/ferryman-data/ferryman/commit/ba177d2c1cacce296a52081c408c8e630a8f6bf1))
* **web:** wrap a long key or cursor column on a pipeline's page, never cut it ([02d3958](https://github.com/ferryman-data/ferryman/commit/02d3958911f50c7f5ddd22dad46f3dbc2d4afd7b))


### Design

* **web:** a skeleton pulses, a loading select runs a line, and a pipeline's page loads in its own shape ([248b402](https://github.com/ferryman-data/ferryman/commit/248b402fbc10110dae9b6713312e9b41e518f203)), closes [#350](https://github.com/ferryman-data/ferryman/issues/350)

## [0.27.0](https://github.com/ferryman-data/ferryman/compare/v0.26.1...v0.27.0) (2026-11-14)


### Features

* **web:** show skeletons while content loads, and say so in a control whose choices are loading ([36dd83d](https://github.com/ferryman-data/ferryman/commit/36dd83df9e537ab73f93c4921fde8ad2ddccb202)), closes [#350](https://github.com/ferryman-data/ferryman/issues/350)


### Bug fixes

* **web:** leave Duration and Skip out of the runs skeleton on a phone ([7ef925d](https://github.com/ferryman-data/ferryman/commit/7ef925d0354ba98a168fd93954ef5c310b23c3e0)), closes [#350](https://github.com/ferryman-data/ferryman/issues/350)
* **web:** put skeleton cells under their headings, keep refreshing rows at full contrast ([4c761da](https://github.com/ferryman-data/ferryman/commit/4c761daebd56fb2404749dd196813fba533b95e5)), closes [#350](https://github.com/ferryman-data/ferryman/issues/350)

## [0.26.1](https://github.com/ferryman-data/ferryman/compare/v0.26.0...v0.26.1) (2026-11-14)


### Bug fixes

* **web:** update react-router to 7.18.5 ([08a3c3f](https://github.com/ferryman-data/ferryman/commit/08a3c3f5fa6de4b8992a701f61cea818d5b17a6f)), closes [#297](https://github.com/ferryman-data/ferryman/issues/297)

## [0.26.0](https://github.com/ferryman-data/ferryman/compare/v0.25.0...v0.26.0) (2026-11-14)


### Features

* filter pipelines by status and connection, and GET /pipelines by status and name ([83d08a7](https://github.com/ferryman-data/ferryman/commit/83d08a7acc32880fbca4dbc9a33bdf164cae4fae)), closes [#290](https://github.com/ferryman-data/ferryman/issues/290)
* filter sent alerts by status and follow a pending one ([7444b4d](https://github.com/ferryman-data/ferryman/commit/7444b4d4436ac1eb9b4d503b77b66296a2d3b0e1)), closes [#290](https://github.com/ferryman-data/ferryman/issues/290)
* filter the audit log by person and date, link its targets and download it as CSV ([fc749fc](https://github.com/ferryman-data/ferryman/commit/fc749fc6383ce9940491c63f7cf1c3e78350e522)), closes [#290](https://github.com/ferryman-data/ferryman/issues/290)
* refresh and search the Catalog ([39c15cf](https://github.com/ferryman-data/ferryman/commit/39c15cf58453cf44b33716b1f379633d41a4e464)), closes [#289](https://github.com/ferryman-data/ferryman/issues/289)
* show which pipelines use a connection ([0d431da](https://github.com/ferryman-data/ferryman/commit/0d431da7c39d21fbf43ab0e45df8637c58927a7d)), closes [#287](https://github.com/ferryman-data/ferryman/issues/287)
* **web:** compare a pipeline's copied columns with the source on request ([a2ef948](https://github.com/ferryman-data/ferryman/commit/a2ef948525b02aee43e1b57a347ad68d63022b36)), closes [#286](https://github.com/ferryman-data/ferryman/issues/286)
* **web:** copy a run's id and error from its expanded row ([3063752](https://github.com/ferryman-data/ferryman/commit/3063752104b591f7824d3b44a2971a8894af7301)), closes [#291](https://github.com/ferryman-data/ferryman/issues/291)
* **web:** filter the connections and users lists by name ([081e3ef](https://github.com/ferryman-data/ferryman/commit/081e3efeb710c83ea5273cb2bde2e70c829cb10d)), closes [#290](https://github.com/ferryman-data/ferryman/issues/290)
* **web:** keep list filters and the page in the address ([cc40651](https://github.com/ferryman-data/ferryman/commit/cc40651d752280d241823519593924bb77f216c2)), closes [#285](https://github.com/ferryman-data/ferryman/issues/285)
* **web:** show the columns a pipeline copies and how it reads its files on its page ([e9e7ec5](https://github.com/ferryman-data/ferryman/commit/e9e7ec5fd08acd36c05bc20c6448416fec0e1222)), closes [#286](https://github.com/ferryman-data/ferryman/issues/286)
* **web:** sort the pipelines list from its column headings ([c2b5a94](https://github.com/ferryman-data/ferryman/commit/c2b5a94c20e188b7572c61d464b9faae4f12545c)), closes [#290](https://github.com/ferryman-data/ferryman/issues/290)


### Bug fixes

* answer the review of [#364](https://github.com/ferryman-data/ferryman/issues/364) ([0357b09](https://github.com/ferryman-data/ferryman/commit/0357b09dabeecd1c7cbc8a1ef7de4aa755d12995))
* **api:** stop telling users to repoint a pipeline, which can't be done ([6ecad1e](https://github.com/ferryman-data/ferryman/commit/6ecad1ed495ce95937db9baae75fb3edf0ab232f))
* name a connection the viewer may not use in the audit log without linking it ([6697182](https://github.com/ferryman-data/ferryman/commit/6697182032dd27e10ada5f8e6e1335a22df48666))
* **web:** ask about a pending alert every 15 seconds, not every 3 ([3615571](https://github.com/ferryman-data/ferryman/commit/3615571a727caa537f3ad9078729738c45ee9b6d))
* **web:** format numbers and dates as US English in every browser ([e764d69](https://github.com/ferryman-data/ferryman/commit/e764d69b6a79ce91dc5e8999b1fc2bb19203c718))
* **web:** leave a page's header actions out of a print ([ad075ae](https://github.com/ferryman-data/ferryman/commit/ad075ae484e1ecd5b0c01aed1874dcae64c5a7a4))
* **web:** show the sort list wherever a sorting heading is hidden, with every order ([baa9279](https://github.com/ferryman-data/ferryman/commit/baa92799a64ec4938c62ca650a9e31f30b9306b3))
* **web:** show times on the viewer's own 12- or 24-hour clock ([38dbfb4](https://github.com/ferryman-data/ferryman/commit/38dbfb4ddc50a877d402b2bf7da0e820e082b6b0))
* **web:** take only a page a number can hold, and sort pipelines from a list on a phone ([bd275e4](https://github.com/ferryman-data/ferryman/commit/bd275e41c3c15febe8fd8ec7befef952a2976443))

## [0.25.0](https://github.com/ferryman-data/ferryman/compare/v0.24.2...v0.25.0) (2026-11-14)


### ⚠ BREAKING CHANGES

* the web app and the API can no longer be shown in a frame on another page. A server of your own in front of the built files should send the headers in web/security-headers.conf; Strict-Transport-Security stays your TLS proxy's to send.

### Features

* **web:** ship the fonts with the app instead of loading them from Google ([d6dc768](https://github.com/ferryman-data/ferryman/commit/d6dc768aec0cc174f5cd6869f57da300cc94d90a)), closes [#316](https://github.com/ferryman-data/ferryman/issues/316)
* **web:** show switch and selection states in forced colors, and print the page alone ([39190d9](https://github.com/ferryman-data/ferryman/commit/39190d9c4185ea5addb8b574d2c8abaa1cf450cf)), closes [#319](https://github.com/ferryman-data/ferryman/issues/319)


### Bug fixes

* send security headers from the web image and the API ([4cd6232](https://github.com/ferryman-data/ferryman/commit/4cd6232bd73e9f3c75a58c27bbbc44531529a257)), closes [#302](https://github.com/ferryman-data/ferryman/issues/302)
* **web:** clear the SPA's drift from its own rules ([8b95da0](https://github.com/ferryman-data/ferryman/commit/8b95da002f5b4d4c39d2a2c3dc1ffc1cd679283a)), closes [#282](https://github.com/ferryman-data/ferryman/issues/282)
* **web:** keep every table column in print, fitted to the page ([031a046](https://github.com/ferryman-data/ferryman/commit/031a04655e3fe32dad27daa40a232ffde78b855f))
* **web:** refuse every unit and every zero in Stylelint, and keep row toggles in print ([a551114](https://github.com/ferryman-data/ferryman/commit/a5511145fbc6cbbba3790a72ed1655d735f032e7))

## [0.24.2](https://github.com/ferryman-data/ferryman/compare/v0.24.1...v0.24.2) (2026-11-13)


### Bug fixes

* fit an open Select or folder list to the room beside its control ([9d05653](https://github.com/ferryman-data/ferryman/commit/9d05653361b21e12b0cc5e731c49bb2a1449e256)), closes [#281](https://github.com/ferryman-data/ferryman/issues/281)
* keep the permission tiles, a long email and a fractional width inside the layout ([eed0a76](https://github.com/ferryman-data/ferryman/commit/eed0a768255dfea3d61b2039863e86ba1c93d67c)), closes [#322](https://github.com/ferryman-data/ferryman/issues/322)
* show no count on Overview before its data loads, or after it failed to ([42fc851](https://github.com/ferryman-data/ferryman/commit/42fc85164b43cbe4a52e6e2a17c73f461b3a5e03)), closes [#277](https://github.com/ferryman-data/ferryman/issues/277)
* start the app when the browser blocks storage ([9aa4f3a](https://github.com/ferryman-data/ferryman/commit/9aa4f3ab0d1c5edfb2b87ba8745bd281d1db691c)), closes [#278](https://github.com/ferryman-data/ferryman/issues/278)
* **web:** Data flow suits a phone, keeps an opened table open, and words its note for the keyboard ([5f44ff0](https://github.com/ferryman-data/ferryman/commit/5f44ff0118074c55bdc2c95a12c438d453efafb7)), closes [#313](https://github.com/ferryman-data/ferryman/issues/313)
* **web:** keep the permission status line mounted, and read the theme from the page without storage ([23764fa](https://github.com/ferryman-data/ferryman/commit/23764fa8a87d468affbecefb64561486d2a56e6f))
* **web:** role and cloud credential forms say why they are blocked and what a tick moved ([fabf1f6](https://github.com/ferryman-data/ferryman/commit/fabf1f6a2a2d6f848b49ae926c97e2d6616d4387)), closes [#314](https://github.com/ferryman-data/ferryman/issues/314)
* **web:** the pipeline edit form says why Save is disabled, and submits on Enter ([209f5a2](https://github.com/ferryman-data/ferryman/commit/209f5a22c8d0d45a54c96aecd0631a308a0b1439)), closes [#279](https://github.com/ferryman-data/ferryman/issues/279)
* **web:** the restart dialog offers a past run only from a list on screen ([7e60858](https://github.com/ferryman-data/ferryman/commit/7e6085892817e9935489120625522cb043c396f2)), closes [#312](https://github.com/ferryman-data/ferryman/issues/312)

## [0.24.1](https://github.com/ferryman-data/ferryman/compare/v0.24.0...v0.24.1) (2026-11-13)


### Bug fixes

* bring a dialog's refusal into view when the dialog scrolls ([562a23d](https://github.com/ferryman-data/ferryman/commit/562a23d69c6e815647a4c6272fb76a86bfc508d0))
* keep a field's tip open on the way to it, and a focused field clear of a dialog's buttons ([8cc0962](https://github.com/ferryman-data/ferryman/commit/8cc0962e57b035308f2e4b2600fc06863b59de2b))
* show a refused role delete once, and keep a blocked button's focus outline readable ([149c477](https://github.com/ferryman-data/ferryman/commit/149c47787524d9b0b7c1ce83e7cd101f309ab754))

## [0.24.0](https://github.com/ferryman-data/ferryman/compare/v0.23.0...v0.24.0) (2026-11-12)


### Features

* count the changes a CDC or change tracking run skipped ([5380608](https://github.com/ferryman-data/ferryman/commit/53806084469093ad03495c8cab3e21bbe1445742)), closes [#245](https://github.com/ferryman-data/ferryman/issues/245)


### Bug fixes

* add _extracted_at and _deleted_at to a Delta table Ferryman didn't make ([0f67d05](https://github.com/ferryman-data/ferryman/commit/0f67d050eebeb80f983d4748983e1ce1937d0acc)), closes [#256](https://github.com/ferryman-data/ferryman/issues/256)
* count a delete after a truncate as skipped on Delta, as the other destinations do ([369245f](https://github.com/ferryman-data/ferryman/commit/369245fff60a8004a861059c2461be821288c700))
* keep a varchar key column on SQL Server, and widen fixed-width text to nvarchar ([5a615e0](https://github.com/ferryman-data/ferryman/commit/5a615e05ccaa07ce2b6eab07c53c3a8b53695433))
* keep every character when a SQL Server table's column is varchar ([7414637](https://github.com/ferryman-data/ferryman/commit/74146375e7ef27f66217ee853348307f62bbd5bd)), closes [#255](https://github.com/ferryman-data/ferryman/issues/255)
* run on a SQL Server table that has a geography, geometry or hierarchyid column ([f929113](https://github.com/ferryman-data/ferryman/commit/f9291139050266fe040c35cfd7d2e7e83ee43496)), closes [#258](https://github.com/ferryman-data/ferryman/issues/258)
* write a varchar key on SQL Server in its own code page, not the database's ([eca2751](https://github.com/ferryman-data/ferryman/commit/eca27511db010ff864759dcefb32be6ed630006f))


### Performance

* read only the columns a pipeline copies from SQL Server ([c4f0541](https://github.com/ferryman-data/ferryman/commit/c4f0541d7759e45fce7998c79dfc1245aaebf9a7)), closes [#263](https://github.com/ferryman-data/ferryman/issues/263)

## [0.23.0](https://github.com/ferryman-data/ferryman/compare/v0.22.0...v0.23.0) (2026-11-12)


### Features

* name a connector module that failed to import where its connector is missed ([0dfdfc2](https://github.com/ferryman-data/ferryman/commit/0dfdfc21bfe48c20a257831285b7ddcbd964b18c)), closes [#334](https://github.com/ferryman-data/ferryman/issues/334)


### Bug fixes

* copy Postgres ranges and a time of 24:00:00 as the source has them ([174c81a](https://github.com/ferryman-data/ferryman/commit/174c81a020c86506ecb7fe39bfd1d5fee60f0da2)), closes [#326](https://github.com/ferryman-data/ferryman/issues/326)
* end the Postgres source's read transaction when its rows are read ([e71099c](https://github.com/ferryman-data/ferryman/commit/e71099c0743226d5f4c7d2bf529817b07248c6dd)), closes [#259](https://github.com/ferryman-data/ferryman/issues/259)
* keep a source and a destination module that both failed to import apart ([6850cf9](https://github.com/ferryman-data/ferryman/commit/6850cf9a07065cb74bb9f7b72b30448a9d4468ae))
* leave a folder with an empty name out of the folder picker ([3f6f8c4](https://github.com/ferryman-data/ferryman/commit/3f6f8c4897a65e4b14268a03669be12a0bd3e398)), closes [#262](https://github.com/ferryman-data/ferryman/issues/262)
* refuse a slash in a folder search, and check a connection lists folders before connecting ([b06a9e9](https://github.com/ferryman-data/ferryman/commit/b06a9e9b28413f82555352577988d77f7f330639)), closes [#270](https://github.com/ferryman-data/ferryman/issues/270)


### Performance

* stage a CDC update once under REPLICA IDENTITY FULL ([deb6386](https://github.com/ferryman-data/ferryman/commit/deb638683a3ad9e63bddff71036d462fb95be6e4)), closes [#260](https://github.com/ferryman-data/ferryman/issues/260)

## [0.22.0](https://github.com/ferryman-data/ferryman/compare/v0.21.2...v0.22.0) (2026-11-12)


### Features

* read one run by its id, and filter run lists by time and several statuses ([4c9d429](https://github.com/ferryman-data/ferryman/commit/4c9d429c63a90a0171c3329ee41abd9d7b86e631)), closes [#272](https://github.com/ferryman-data/ferryman/issues/272)


### Bug fixes

* bound the names, columns, namespaces, descriptions and offsets a request sets ([6a40aef](https://github.com/ferryman-data/ferryman/commit/6a40aefe5d915d1ae8af4471b0ced6dbac80406f)), closes [#269](https://github.com/ferryman-data/ferryman/issues/269)
* have pre-flight refuse a type_change, blank stream or time limit create refuses ([8ffcbdd](https://github.com/ferryman-data/ferryman/commit/8ffcbdd8f755b99e171d36fbeacc8acebd3a80fa)), closes [#271](https://github.com/ferryman-data/ferryman/issues/271)
* keep a watermark and a paging key out of two source errors ([04ab460](https://github.com/ferryman-data/ferryman/commit/04ab4607fff7cea2bb5f1ae231d5eac4b0e87a77)), closes [#337](https://github.com/ferryman-data/ferryman/issues/337)
* refuse deleting a role a connection or cloud credential is restricted to ([8612429](https://github.com/ferryman-data/ferryman/commit/8612429604e22686ae364587c502d83cbe8ca68c)), closes [#266](https://github.com/ferryman-data/ferryman/issues/266)
* refuse two pipelines made at once onto one table through different connections ([8a1df8f](https://github.com/ferryman-data/ferryman/commit/8a1df8f2fbee693079bb16bcb49af37c3ff24391)), closes [#267](https://github.com/ferryman-data/ferryman/issues/267)


### Performance

* read each pipeline's latest run by one index probe in the pipeline lists ([2aff15c](https://github.com/ferryman-data/ferryman/commit/2aff15c9d301af40171b7eba7fd567657b90593d)), closes [#273](https://github.com/ferryman-data/ferryman/issues/273)

## [0.21.2](https://github.com/ferryman-data/ferryman/compare/v0.21.1...v0.21.2) (2026-11-12)


### Bug fixes

* restart the release stack's web container when its API is replaced ([1f9d128](https://github.com/ferryman-data/ferryman/commit/1f9d128f443f30ac120f479a6233c4cda6029cfc))

## [0.21.1](https://github.com/ferryman-data/ferryman/compare/v0.21.0...v0.21.1) (2026-11-12)


### Bug fixes

* check the pipeline again when pre-flight's request changes, and drop the row cap's hold with its field ([e4487ba](https://github.com/ferryman-data/ferryman/commit/e4487ba77e7db1845736a8c4b16ccbbac5a7f1c3))

## [0.21.0](https://github.com/ferryman-data/ferryman/compare/v0.20.2...v0.21.0) (2026-11-12)


### ⚠ BREAKING CHANGES

* migration 0035 adds an index to pipeline_runs. Run alembic upgrade head before starting the new version; on a large run history the index build blocks writes to that table while it runs.
* a process whose FERRYMAN_STALE_CLAIM_THRESHOLD_SECONDS is less than twice its FERRYMAN_WORKER_HEARTBEAT_SECONDS no longer starts. Raise the threshold or lower the heartbeat, on the workers and the scheduler alike. The defaults (600 and 30) need no change.

### Bug fixes

* count a run's known row counts when another is unknown ([31f8291](https://github.com/ferryman-data/ferryman/commit/31f8291ce4bbe36fffdb794efb6704a296ddca23))
* count the sweep's wait from a tick that finished ([edf19a8](https://github.com/ferryman-data/ferryman/commit/edf19a89914a75bd22de97c5b72c0717c3203b26))
* hold the stale-claim sweep until workers have had time to beat after an outage ([7badfab](https://github.com/ferryman-data/ferryman/commit/7badfab014aefcce2d096fb1a03289479b2a8f66)), closes [#249](https://github.com/ferryman-data/ferryman/issues/249)
* interrupt the database call of a run that was canceled or reclaimed ([a95fd12](https://github.com/ferryman-data/ferryman/commit/a95fd124aef619599bd46b9d0b51ea15b84ce081)), closes [#250](https://github.com/ferryman-data/ferryman/issues/250)
* measure the sweep's wait against the tick interval, from when a tick began ([6e8c4dd](https://github.com/ferryman-data/ferryman/commit/6e8c4dd01c2949d10d88024878c2f3697bca3744))
* never rewrite a run that ended, and let nothing after success fail it ([9fe3417](https://github.com/ferryman-data/ferryman/commit/9fe34177627b1121bc4a9b1023d00556978d95d0)), closes [#247](https://github.com/ferryman-data/ferryman/issues/247)
* record a panic in a connector as a failed run instead of losing the worker ([b3c6519](https://github.com/ferryman-data/ferryman/commit/b3c6519f5fe918f46694b502fc25f69ff988f74b)), closes [#248](https://github.com/ferryman-data/ferryman/issues/248)
* refuse interval and batch settings that are zero or negative ([54a985d](https://github.com/ferryman-data/ferryman/commit/54a985d80b9a4393ec7f2159650e694f9f3a736a)), closes [#253](https://github.com/ferryman-data/ferryman/issues/253)
* stamp a connection move with the clock runs are queued by ([a74e389](https://github.com/ferryman-data/ferryman/commit/a74e389bc483ef69657bc1a292fca719371cf492))
* stamp a run's place in the queue from the database's clock ([6fe5084](https://github.com/ferryman-data/ferryman/commit/6fe508465bfd97cecbd0df09706cfe4158cf906d)), closes [#251](https://github.com/ferryman-data/ferryman/issues/251)
* store a row count the destination can't tell as unknown, not as -1 ([0349d24](https://github.com/ferryman-data/ferryman/commit/0349d246962c113bdd82e67f70dfcd91108556a8))


### Performance

* index each pipeline's successful runs for the SLA check ([7fb00dd](https://github.com/ferryman-data/ferryman/commit/7fb00ddc4e3485cc2fc6902f0222d5659943b5c5)), closes [#254](https://github.com/ferryman-data/ferryman/issues/254)

## [0.20.2](https://github.com/ferryman-data/ferryman/compare/v0.20.1...v0.20.2) (2026-11-11)


### Bug fixes

* fail as a configuration error on destination objects a run can't write ([47a9264](https://github.com/ferryman-data/ferryman/commit/47a926420c87c513607f3ed3ba90b305aa87ffa1)), closes [#328](https://github.com/ferryman-data/ferryman/issues/328)
* give up on a lock when dropping a pipeline's table ([d41c278](https://github.com/ferryman-data/ferryman/commit/d41c27869c13bf604ea204fe2a3dcffe1871eb53)), closes [#331](https://github.com/ferryman-data/ferryman/issues/331)
* read an empty schema setting as the default in the connectors too ([792a262](https://github.com/ferryman-data/ferryman/commit/792a262c12ccc05ca3bd53e1cd7381a097df4412)), closes [#330](https://github.com/ferryman-data/ferryman/issues/330)
* refuse a copied column whose name the destination would cut ([d033e54](https://github.com/ferryman-data/ferryman/commit/d033e5499a1fb5b0e6261f30f139f1abac13e6b9)), closes [#324](https://github.com/ferryman-data/ferryman/issues/324)
* refuse a target name an enum or domain holds, and keep kept names off incoming columns ([7a1e965](https://github.com/ferryman-data/ferryman/commit/7a1e96548819f370437dc527f35f1fb6682dfe2c))
* refuse to rebuild a column a generated column, trigger or policy reads ([09cac1e](https://github.com/ferryman-data/ferryman/commit/09cac1edbe3fe21c6c38f65db6f2819e5a82b3ec)), closes [#329](https://github.com/ferryman-data/ferryman/issues/329)
* show the key of a table whose key is Ferryman's unique index in the Catalog ([64ed4e4](https://github.com/ferryman-data/ferryman/commit/64ed4e41fdf6b9e26661e2fa1951534f1727c085)), closes [#333](https://github.com/ferryman-data/ferryman/issues/333)

## [0.20.1](https://github.com/ferryman-data/ferryman/compare/v0.20.0...v0.20.1) (2026-11-11)


### Bug fixes

* count a role as a grant of the connections restricted to it ([f04923c](https://github.com/ferryman-data/ferryman/commit/f04923c9c3eb1054ad52305c888c57381748c173)), closes [#265](https://github.com/ferryman-data/ferryman/issues/265)
* count a sign-in attempt before checking it, and bound what sign-in takes ([f9d766c](https://github.com/ferryman-data/ferryman/commit/f9d766c39a2924a9fffc2a4832ded8ae52c9842b)), closes [#268](https://github.com/ferryman-data/ferryman/issues/268)
* declare a source's column type only when the whole string is a built-in type ([ea394e6](https://github.com/ferryman-data/ferryman/commit/ea394e6d1a5b5be8cc4154d2928f2cef6dd3ce37)), closes [#327](https://github.com/ferryman-data/ferryman/issues/327)
* keep a control-plane host's name in use where its hostaddr entry is empty ([0fd6ed1](https://github.com/ferryman-data/ferryman/commit/0fd6ed1aa3fa03bc07e3304ca4ec9e7cddf4054d))
* keep connections off the control plane through 0.0.0.0 and when its host can't be resolved ([8ac0c41](https://github.com/ferryman-data/ferryman/commit/8ac0c41753ac4bb371c16065bdd64db02eba9f0f)), closes [#325](https://github.com/ferryman-data/ferryman/issues/325)
* keep live counters when the throttle prunes, and cap the key rate limit too ([d6150ac](https://github.com/ferryman-data/ferryman/commit/d6150ac70dc9bce05d6dea18658c07490a650d33))
* name the kind of value in a source's error, never the value ([35e8ae2](https://github.com/ferryman-data/ferryman/commit/35e8ae2b6e3756a57fb51a2e5e16ab0ae76e4773)), closes [#257](https://github.com/ferryman-data/ferryman/issues/257)
* read the control plane's hosts from the arguments the driver is given ([7867b87](https://github.com/ferryman-data/ferryman/commit/7867b87908c0fa5922c34bcdf4de84016ba5c17c))
* refuse a malformed type string without backtracking through its spaces ([03eae0b](https://github.com/ferryman-data/ferryman/commit/03eae0ba866343fa52a00451d049c9b108272092))
* refuse cloud metadata addresses outside the link-local range and inside IPv6 ones ([559d95c](https://github.com/ferryman-data/ferryman/commit/559d95c57cbe5726d9fa855643dcd992d8c2b3b8)), closes [#332](https://github.com/ferryman-data/ferryman/issues/332)

## [0.20.0](https://github.com/ferryman-data/ferryman/compare/v0.19.1...v0.20.0) (2026-11-11)


### ⚠ BREAKING CHANGES

* _extracted_at is now the read that last wrote the row (first copied, or last found changed), no longer the last read that saw it; it stops moving for rows that don't change. A run's updated count is the rows that changed, and unchanged rows count as skipped.

### Features

* write a row only when it changed ([d7242ca](https://github.com/ferryman-data/ferryman/commit/d7242ca7a03062566cecf35c03f30502c32a8ffb))


### Bug fixes

* tell an interval and a case change apart from the value stored on Postgres ([f4dd41b](https://github.com/ferryman-data/ferryman/commit/f4dd41bd5a8e0f184d798777672178afb04dd283))
* write a change of only a time's offset on SQL Server ([6083b98](https://github.com/ferryman-data/ferryman/commit/6083b9861aea4dd5a90be0ddd9a935f189289b05))

## [0.19.1](https://github.com/ferryman-data/ferryman/compare/v0.19.0...v0.19.1) (2026-11-10)


### Bug fixes

* wait for the connector catalog before a source can be chosen ([6ab8d42](https://github.com/ferryman-data/ferryman/commit/6ab8d4241ee7f6c8aa04eb315b59440eb874f126))

## [0.19.0](https://github.com/ferryman-data/ferryman/compare/v0.18.2...v0.19.0) (2026-11-10)


### Features

* browse Blob Storage folders a level at a time, or type the path ([5fdaba0](https://github.com/ferryman-data/ferryman/commit/5fdaba07eb839e7633e517224535da6c97d68b3f))


### Bug fixes

* ask nothing more of a source once its folder picker is closed ([f44413c](https://github.com/ferryman-data/ferryman/commit/f44413c53f135e158763a740e735ea03d551a280))
* clear the folder field when the wizard clears the folder ([2ff36f8](https://github.com/ferryman-data/ferryman/commit/2ff36f8760d21320be8cac4df398e367eec6e9cf))
* keep a level of the folder picker within its limit ([1e3e03d](https://github.com/ferryman-data/ferryman/commit/1e3e03dd389920eec350e507f6a6dfbd0632011a))
* keep the spaces of a folder name typed in the picker ([47b42d8](https://github.com/ferryman-data/ferryman/commit/47b42d89bb1d3dfc7c7f135185b97d3fe36e9e13))
* open the folder picker at the top when the whole container is chosen ([2cb143c](https://github.com/ferryman-data/ferryman/commit/2cb143ccb125107c3f526f6639ad26b26084124d))

## [0.18.2](https://github.com/ferryman-data/ferryman/compare/v0.18.1...v0.18.2) (2026-11-10)


### Design

* layer the surfaces, darken the sidebar and drop the honeycomb ([2b5ee95](https://github.com/ferryman-data/ferryman/commit/2b5ee9515699918bc46e23d028fcb3a0471791ad))

## [0.18.1](https://github.com/ferryman-data/ferryman/compare/v0.18.0...v0.18.1) (2026-11-10)


### Design

* head the sign-in card with the whole Ferryman logo ([6341be0](https://github.com/ferryman-data/ferryman/commit/6341be0d604bd487d2abca748ce9dcd70998717a))
* show the Ferryman logo, recolored to the app ([2f798f7](https://github.com/ferryman-data/ferryman/commit/2f798f722d114cd209b1099ee89cb36664b9b75e))

## [0.18.0](https://github.com/ferryman-data/ferryman/compare/v0.17.0...v0.18.0) (2026-11-10)


### Features

* read Azure Cosmos DB containers ([7513ae5](https://github.com/ferryman-data/ferryman/commit/7513ae5219564ddfdc7aee4ef7853066eeefa0bb))


### Bug fixes

* read a Cosmos DB change made during a run in the next one ([eb12494](https://github.com/ferryman-data/ferryman/commit/eb12494208dd68a267bee228721c35221ded2d85))
* read a Cosmos DB partition key path with a quoted segment ([031bf9a](https://github.com/ferryman-data/ferryman/commit/031bf9a15a9ba80ee20de58bf1facb4dc19e51c5))

## [0.17.0](https://github.com/ferryman-data/ferryman/compare/v0.16.1...v0.17.0) (2026-11-09)


### ⚠ BREAKING CHANGES

* DataRoute is now Ferryman. Before upgrading:
    - Rename every DATAROUTE_* variable to FERRYMAN_* on the API, the workers, the scheduler and the
      migration step, env-backed secrets included (DATAROUTE_SECRET_<NAME> becomes
      FERRYMAN_SECRET_<NAME>). The old names are never read, and a process that finds one set refuses
      to start and names it.
    - Pull ghcr.io/ferryman-data/ferryman-{api,worker,scheduler,web}; ghcr.io/nathan-sauer/dataroute-*
      gets no new releases.
    - Prometheus metrics are renamed from dataroute_* to ferryman_*: update dashboards, alert rules and
      recording rules.
    - The commands are ferryman-worker, ferryman-scheduler, ferryman-api and ferryman-rotate-secrets;
      log records come from the ferryman.* loggers.
    - The Catalog API's table field `dataroute` is now `ferryman`.
    - AWS cloud credentials assume their role with RoleSessionName "ferryman": update any trust policy
      that tests sts:RoleSessionName.
    - Alert messages start with "Ferryman:" and are sent with User-Agent Ferryman-alerts.
    - The guide moves to https://ferryman-data.github.io/ferryman/.
    - The local compose stack's control-plane database is now `ferryman`; Running locally says how to
      keep an existing volume.

### Features

* rename the product to Ferryman ([f90aa1b](https://github.com/ferryman-data/ferryman/commit/f90aa1be5162fcb90421a93e0534a926d8c45424))

## [0.16.1](https://github.com/nathan-sauer/DataRoute/compare/v0.16.0...v0.16.1) (2026-11-09)


### Design

* give the Data flow diagram depth: a canvas, kinds of card and arrowheads ([ca96820](https://github.com/nathan-sauer/DataRoute/commit/ca96820165b0355916294566cc67b0ced597d83d))

## [0.16.0](https://github.com/nathan-sauer/DataRoute/compare/v0.15.1...v0.16.0) (2026-11-09)


### Features

* show how data flows from sources through pipelines to destinations ([f00f2ef](https://github.com/nathan-sauer/DataRoute/commit/f00f2ef72b9b3f7047a4d36fafdf3bfaf78c3fab)), closes [#212](https://github.com/nathan-sauer/DataRoute/issues/212)


### Bug fixes

* count a run in Data flow's totals whenever it is shown finished ([1a24f5a](https://github.com/nathan-sauer/DataRoute/commit/1a24f5aa6f5ec4550674573d0d740598a290cc0d))
* follow a run in flight on the Data flow page ([a274d39](https://github.com/nathan-sauer/DataRoute/commit/a274d394b95fba473b88fe1bbf0ed73383558b72))
* keep Data flow tables apart whose names read the same once joined ([eb664ff](https://github.com/nathan-sauer/DataRoute/commit/eb664ffdd022678ab8e27a674c61384a473f0e3c))
* never show one window's Data flow totals under another's name ([1a3a645](https://github.com/nathan-sauer/DataRoute/commit/1a3a64542f204f7980dbcaffa91cd51605d6a4d0))
* open Data flow's table while it loads or there are no pipelines ([0d085c2](https://github.com/nathan-sauer/DataRoute/commit/0d085c2a475f5449e9f7e2052f7050367e0b01bd))
* redraw Data flow lines when any card changes size ([d26546e](https://github.com/nathan-sauer/DataRoute/commit/d26546e1046f1edb712004595b2b380d0da4892b))
* say where Data flow totals start though an idle pipeline keeps an older run ([428657e](https://github.com/nathan-sauer/DataRoute/commit/428657e00c5f89ef2d502b39e8ec9117f8c051b7))
* say where Data flow's kept run history starts, not that totals start there ([14c5265](https://github.com/nathan-sauer/DataRoute/commit/14c52657b57aecd2f8bf55d915189cf7a41193d1))
* show a queued Data flow pipeline as Queued, not Running ([e68dd33](https://github.com/nathan-sauer/DataRoute/commit/e68dd33fd74c068a91d1deb13b5ee78c0f89254a))


### Performance

* build Data flow's neighbor lists in place, and walk a path once per card ([ffbe613](https://github.com/nathan-sauer/DataRoute/commit/ffbe613076308469777cf4812a4f4449ab06cea3))
* order Data flow's cards in one pass over the links ([ade03ed](https://github.com/nathan-sauer/DataRoute/commit/ade03eda165b880ed3201a6c75bcdd03fac5394d))
* walk a Data flow card's path over its neighbors only ([2845b9d](https://github.com/nathan-sauer/DataRoute/commit/2845b9dc11749c505cd48c81299c61bc4743d948))

## [0.15.1](https://github.com/nathan-sauer/DataRoute/compare/v0.15.0...v0.15.1) (2026-11-09)


### Bug fixes

* name Delta and SQL Server column types in the Catalog as their own databases do ([fe5f3f6](https://github.com/nathan-sauer/DataRoute/commit/fe5f3f670befec5b20e135950b02edd66361e5af))


### Design

* end the Catalog's tree at tables, with a table's columns in its details only ([6b7f961](https://github.com/nathan-sauer/DataRoute/commit/6b7f96161fa9864080ec5123e97d88e8d1c91c7d))
* show Postgres column types in the Catalog by their short names (varchar, timestamptz) ([e4fec76](https://github.com/nathan-sauer/DataRoute/commit/e4fec760b93baacfbcdb0f2d55a09acf2e96ac51))

## [0.15.0](https://github.com/nathan-sauer/DataRoute/compare/v0.14.2...v0.15.0) (2026-11-08)


### Features

* browse what each destination holds in a Catalog of its schemas, tables and columns ([c76a724](https://github.com/nathan-sauer/DataRoute/commit/c76a724e387aa3f348ab6e03bb1ec380d71a416b)), closes [#214](https://github.com/nathan-sauer/DataRoute/issues/214)


### Bug fixes

* ask once for a Catalog level already loading, so an older failure never hides a newer answer ([c9c546c](https://github.com/nathan-sauer/DataRoute/commit/c9c546cd5603f3037672a58e13c783d8cb43bb0c))
* describe partitioned and INCLUDE-keyed Postgres tables and SQL Server CLR columns in the Catalog ([be787e4](https://github.com/nathan-sauer/DataRoute/commit/be787e46b275e83fe0d6adcda4cbd0c48c0f262c))
* keep the Catalog's details right for restricted connections, hidden pipelines and table switches ([251ed10](https://github.com/nathan-sauer/DataRoute/commit/251ed1084ffcec3c493bbf6bd6d832de70493527))
* name a Catalog table's pipeline by the one database match DataRoute uses ([fae3763](https://github.com/nathan-sauer/DataRoute/commit/fae37638ea0879cd9a66b6dcb6f235a96d87c3a0))
* name only a pipeline on the very database, and list a container past an unreadable Delta table ([0f6f84d](https://github.com/nathan-sauer/DataRoute/commit/0f6f84dfcc003f9b62b47a6e107152d799683172))
* say a Catalog listing was cut short even when nothing in it shows ([df2d509](https://github.com/nathan-sauer/DataRoute/commit/df2d5094bf43ace2579b526f283382c859b1a46d))
* say on a Catalog node's name whether it is open, since choosing it opens it ([2b9ef44](https://github.com/nathan-sauer/DataRoute/commit/2b9ef44f57e79e9f9c7178de3545e653328bc8fc))
* show a Postgres column of a NOT NULL domain as refusing nulls in the Catalog ([92497b3](https://github.com/nathan-sauer/DataRoute/commit/92497b3868aef57effd94676023a9c520f190c2c))


### Performance

* check a Catalog table only against its own namespace's pipelines ([d66da91](https://github.com/nathan-sauer/DataRoute/commit/d66da91e1faf72c19bcb310cc25d63ca20b6bf43))


### Design

* say a column allows nulls, not that it accepts empty values, in run details and the guide ([2fb74a1](https://github.com/nathan-sauer/DataRoute/commit/2fb74a10a7d15ac23aad14429f7a6a72382a70d0))
* say whether a Catalog column allows nulls, with a check, as database tools do ([2475242](https://github.com/nathan-sauer/DataRoute/commit/2475242e2b7f1a16a41f2d9e3f0bc31836816cc9))

## [0.14.2](https://github.com/nathan-sauer/DataRoute/compare/v0.14.1...v0.14.2) (2026-11-08)


### Bug fixes

* copy every column in payload mode, and offer the refill restart only where it fills ([b85bc18](https://github.com/nathan-sauer/DataRoute/commit/b85bc186c2ee22bda6b50ce0174f920967b90b02))
* read a Blob Storage file with a column the newest files lack when a column list leaves it out ([5654629](https://github.com/nathan-sauer/DataRoute/commit/5654629194fd7d864b296d614bfaba41fc0b65ae))
* refuse a column list with malformed read options instead of answering 500 ([2cdcedd](https://github.com/nathan-sauer/DataRoute/commit/2cdceddbf7c8f139705db58bca5f6f6c12b12d9c))
* say a column copied again stays empty in old rows only under APPEND ([2bb0f59](https://github.com/nathan-sauer/DataRoute/commit/2bb0f590c1ff99107cd5c9fa9d8142d753c50059))
* say what a restart from the beginning does where the edit form offers one ([adeaa47](https://github.com/nathan-sauer/DataRoute/commit/adeaa47e215753470d9a4c807ed46e47c00864b5))
* type only the copied columns of a Blob Storage row, so one left out never fails a run ([1695cee](https://github.com/nathan-sauer/DataRoute/commit/1695cee882f6cc1b300fd641e7ae64814ff967a6))
* wait for a NOT NULL column's empty rows to be filled instead of failing every run ([39f8250](https://github.com/nathan-sauer/DataRoute/commit/39f8250f2350f665adccd6ac5c50717fdb1b184f))


### Performance

* work out a Blob Storage read's copied columns once a read, not once a row ([2279e5f](https://github.com/nathan-sauer/DataRoute/commit/2279e5f4f8fe1a95a1606a68ed581f074dab81ab))

## [0.14.1](https://github.com/nathan-sauer/DataRoute/compare/v0.14.0...v0.14.1) (2026-11-08)


### Bug fixes

* drop discovery only from checkpoints before this run in the readers' order ([e20cab7](https://github.com/nathan-sauer/DataRoute/commit/e20cab73c510bd6028c08df1f6f62e17ab7d11d2))
* save no discovery on a checkpoint that isn't the pipeline's latest ([a5ec2cf](https://github.com/nathan-sauer/DataRoute/commit/a5ec2cfb9020b58c22641518c1dcf01c9c0133c1))
* show a summary of a run's checkpoint discovery, not a folder's every file ([3ae5426](https://github.com/nathan-sauer/DataRoute/commit/3ae54261fe8999907c58739a62f681b4dd4d0975)), closes [#207](https://github.com/nathan-sauer/DataRoute/issues/207)


### Performance

* keep a checkpoint's discovery only on the pipeline's latest checkpoint ([5cf0889](https://github.com/nathan-sauer/DataRoute/commit/5cf08890e2e0c7d7fc0e650bc93e572690a22f9a)), closes [#205](https://github.com/nathan-sauer/DataRoute/issues/205)

## [0.14.0](https://github.com/nathan-sauer/DataRoute/compare/v0.13.1...v0.14.0) (2026-11-07)


### ⚠ BREAKING CHANGES

* a Blob Storage INCREMENTAL pipeline no longer waits 60 seconds before reading a file. Its first run on this version has no record of the files it read and reads its last 10 minutes of files again; rows are matched on the pipeline's key, so nothing doubles.

### Features

* track a Blob Storage folder's newest files by name and ETag ([aeda73e](https://github.com/nathan-sauer/DataRoute/commit/aeda73e193a8098031fb6046117b88a62de96603))


### Bug fixes

* keep a feed replay's rewritten files from moving the window, and out of Delta tables ([ef66fc3](https://github.com/nathan-sauer/DataRoute/commit/ef66fc3bfa31bede6205ef359c2e767e8e1f15f0))
* measure the look-back from the newest file read, and read a late file with the files it trails ([5e57fd9](https://github.com/nathan-sauer/DataRoute/commit/5e57fd99bbc1dd0cd0622f571561da1a078d954a))
* read a late file's replay in the read's order, with the files the feed leaves out ([b8f5f8e](https://github.com/nathan-sauer/DataRoute/commit/b8f5f8e9dbf4925f5912053b56a5d1b45ffc2947))

## [0.13.1](https://github.com/nathan-sauer/DataRoute/compare/v0.13.0...v0.13.1) (2026-11-07)


### Bug fixes

* refuse a test alert to a turned-off channel ([baabb77](https://github.com/nathan-sauer/DataRoute/commit/baabb7719008378dee2075f807f86115088d89fb))

## [0.13.0](https://github.com/nathan-sauer/DataRoute/compare/v0.12.0...v0.13.0) (2026-11-06)


### ⚠ BREAKING CHANGES

* a CDC or CHANGE_TRACKING pipeline under HARD_DELETE or SOFT_DELETE whose re-snapshot finds the source table empty now fails (and is retried) instead of emptying or marking the destination table. If the source really was emptied, clear the destination table yourself.

### Bug fixes

* refuse a change read's empty re-snapshot instead of emptying the table ([55a617c](https://github.com/nathan-sauer/DataRoute/commit/55a617ce01d3903f2f9cec70555678de052f0567))

## [0.12.0](https://github.com/nathan-sauer/DataRoute/compare/v0.11.0...v0.12.0) (2026-11-06)


### Features

* soft deletes for CDC and change tracking ([06cb4c4](https://github.com/nathan-sauer/DataRoute/commit/06cb4c4a535b6c34551553d2a562db84c88b02b4)), closes [#192](https://github.com/nathan-sauer/DataRoute/issues/192)


### Bug fixes

* never count a key a truncate's later changes bring back as soft-deleted ([ba09eca](https://github.com/nathan-sauer/DataRoute/commit/ba09eca89111463a6a7cb8def17644c9b99c08e4))

## [0.11.0](https://github.com/nathan-sauer/DataRoute/compare/v0.10.1...v0.11.0) (2026-11-05)


### Features

* read SQL Server sources by change tracking (CHANGE_TRACKING) ([079e85a](https://github.com/nathan-sauer/DataRoute/commit/079e85a264571b9112e717235b9edafe269be421)), closes [#182](https://github.com/nathan-sauer/DataRoute/issues/182)


### Bug fixes

* begin the change tracking read's snapshot transaction itself ([e439cdd](https://github.com/nathan-sauer/DataRoute/commit/e439cddf883dc57046fc75957a51ae5675de130b))
* order change tracking deletes first, and re-read a restored database ([a433eb3](https://github.com/nathan-sauer/DataRoute/commit/a433eb392dbd84a01abc312eedce3f46dc423aa7))

## [0.10.1](https://github.com/nathan-sauer/DataRoute/compare/v0.10.0...v0.10.1) (2026-11-04)


### Bug fixes

* link a sent alert's pipeline only while the pipeline exists ([2887b37](https://github.com/nathan-sauer/DataRoute/commit/2887b3748ebbfbbbc2e622e38aef854328a573d5)), closes [#141](https://github.com/nathan-sauer/DataRoute/issues/141)
* make page section titles headings ([3a5e8d2](https://github.com/nathan-sauer/DataRoute/commit/3a5e8d238a4f4318dd77e3db0f2aa289612661ce)), closes [#142](https://github.com/nathan-sauer/DataRoute/issues/142)
* offer to clear a pipeline name filter that matches nothing ([ebfa23e](https://github.com/nathan-sauer/DataRoute/commit/ebfa23e15b463f916a29b1e819769ced8d527c9f)), closes [#142](https://github.com/nathan-sauer/DataRoute/issues/142)
* show the whole of a cut audit target or detail on hover ([452de19](https://github.com/nathan-sauer/DataRoute/commit/452de192ab92260e8dbd648609736bfdfb5e4ba5)), closes [#142](https://github.com/nathan-sauer/DataRoute/issues/142)


### Design

* group run counts, and give every exact time in one form ([46c099f](https://github.com/nathan-sauer/DataRoute/commit/46c099f04193f7f39ffc8474318d7841f4f11756)), closes [#142](https://github.com/nathan-sauer/DataRoute/issues/142)
* make every row action an icon button, named and explained ([9472a2e](https://github.com/nathan-sauer/DataRoute/commit/9472a2e375638f7b1a331a6abeb27ad9e09e7e04)), closes [#141](https://github.com/nathan-sauer/DataRoute/issues/141)
* one empty state for every list ([e14192c](https://github.com/nathan-sauer/DataRoute/commit/e14192c7f42993987dc061dd1931738537b65689)), closes [#142](https://github.com/nathan-sauer/DataRoute/issues/142)
* open a cloud credential or an API key from anywhere on its row ([e53f3be](https://github.com/nathan-sauer/DataRoute/commit/e53f3be3378b06b7750bbc81c75e3524b18bab2a)), closes [#141](https://github.com/nathan-sauer/DataRoute/issues/141)

## [0.10.0](https://github.com/nathan-sauer/DataRoute/compare/v0.9.5...v0.10.0) (2026-11-04)


### Features

* set how often, and after how long, a failed run is retried ([f81fd7c](https://github.com/nathan-sauer/DataRoute/commit/f81fd7cd1ae37d618c65b2f166670bd9dd6c4c90)), closes [#128](https://github.com/nathan-sauer/DataRoute/issues/128)


### Bug fixes

* answer a malformed alert channel or cloud credential id with 422 ([4954870](https://github.com/nathan-sauer/DataRoute/commit/4954870c8644d69f0cea55fc9dccaf2128047616)), closes [#135](https://github.com/nathan-sauer/DataRoute/issues/135)
* give no attempt total for a run past its pipeline's current retries ([f77785b](https://github.com/nathan-sauer/DataRoute/commit/f77785bcb95d3009fe8796e1c3232eb618078802)), closes [#128](https://github.com/nathan-sauer/DataRoute/issues/128)
* let a retry's first delay be under a minute, as the API allows ([523b3cf](https://github.com/nathan-sauer/DataRoute/commit/523b3cfc29d41ab4f3c0bd207910a1490affcfca)), closes [#128](https://github.com/nathan-sauer/DataRoute/issues/128)
* refuse null retries in pre-flight, as create and update do ([25765c0](https://github.com/nathan-sauer/DataRoute/commit/25765c0ca2d52778f54d116764de9971d4a416b6)), closes [#128](https://github.com/nathan-sauer/DataRoute/issues/128)
* say a failed run was retried when its retry exists, whatever the retries left ([12a3f6b](https://github.com/nathan-sauer/DataRoute/commit/12a3f6bbfcd1028cd1ceb124cf0a96d41b91d1d4)), closes [#128](https://github.com/nathan-sauer/DataRoute/issues/128)


### Performance

* find each failed run's retry for the whole runs page at once ([f3e0e98](https://github.com/nathan-sauer/DataRoute/commit/f3e0e98d1c9bab32dd1cf9b3a06679f8041adb5a)), closes [#135](https://github.com/nathan-sauer/DataRoute/issues/135)
* read each pipeline's latest run once per scheduler tick ([03f7edc](https://github.com/nathan-sauer/DataRoute/commit/03f7edcb604992f583a2b0dce688843c38d5e12c)), closes [#135](https://github.com/nathan-sauer/DataRoute/issues/135)

## [0.9.5](https://github.com/nathan-sauer/DataRoute/compare/v0.9.4...v0.9.5) (2026-11-04)


### Bug fixes

* fetch on each page only what its role may see ([efa8ea1](https://github.com/nathan-sauer/DataRoute/commit/efa8ea1f49d11eefeb619c38079c25bfe63ed1dc)), closes [#138](https://github.com/nathan-sauer/DataRoute/issues/138)
* keep the edit form's read strategy to what the schema allows ([dccefd1](https://github.com/nathan-sauer/DataRoute/commit/dccefd1ba80d92aa7c29e0af2ffd6266e02c2b28))
* let the pipeline edit form work for a role that can't read the source ([b0c717f](https://github.com/nathan-sauer/DataRoute/commit/b0c717f9f81afdc1e340d1540594028eb2373b7b)), closes [#177](https://github.com/nathan-sauer/DataRoute/issues/177)
* offer CDC only for a table that has a change feed ([7b7732b](https://github.com/nathan-sauer/DataRoute/commit/7b7732b5997f7c3192a173cf37ca1f8ab42cc545)), closes [#108](https://github.com/nathan-sauer/DataRoute/issues/108)
* offer the edit form's other read strategies only once the schema has loaded ([7c756cf](https://github.com/nathan-sauer/DataRoute/commit/7c756cfcb2ce8eb15f6aca29acadbf6dcf45ae1a))
* show connections in each connector's own words ([f9affc3](https://github.com/nathan-sauer/DataRoute/commit/f9affc3fb95d3f2074064706301db1d349a04054)), closes [#139](https://github.com/nathan-sauer/DataRoute/issues/139)

## [0.9.4](https://github.com/nathan-sauer/DataRoute/compare/v0.9.3...v0.9.4) (2026-11-03)


### Bug fixes

* judge DataRoute's key index by its key columns and whether it holds the key ([b2fc163](https://github.com/nathan-sauer/DataRoute/commit/b2fc163e75a54be15f506a6fcf47e82dce89d6ae)), closes [#133](https://github.com/nathan-sauer/DataRoute/issues/133)
* keep a key change whole when a column rebuilds or leaves the key ([94ef8ea](https://github.com/nathan-sauer/DataRoute/commit/94ef8eab8979e4619003e3242a7e8d469e69184a)), closes [#133](https://github.com/nathan-sauer/DataRoute/issues/133)
* keep a replaced key's guarantees: no old index, no empty key ([3f87438](https://github.com/nathan-sauer/DataRoute/commit/3f87438c974027acd15cf7dbb71eedf25946fbf6)), closes [#133](https://github.com/nathan-sauer/DataRoute/issues/133)
* never pad a SQL Server text column that joins the key ([4d57a9c](https://github.com/nathan-sauer/DataRoute/commit/4d57a9c4608cf83c51d719b78b8f004ceed25267)), closes [#133](https://github.com/nathan-sauer/DataRoute/issues/133)

## [0.9.3](https://github.com/nathan-sauer/DataRoute/compare/v0.9.2...v0.9.3) (2026-11-02)


### Bug fixes

* cancel a deleted pipeline's waiting retry under its lock ([4da9614](https://github.com/nathan-sauer/DataRoute/commit/4da9614b69b5cd1ce8da3ddd020cc045cf872de2)), closes [#126](https://github.com/nathan-sauer/DataRoute/issues/126)
* cancel a retry that falls due while a delete cleans up ([6aaf76e](https://github.com/nathan-sauer/DataRoute/commit/6aaf76ef9d0b8242f097d5558527254333ec2a4b)), closes [#126](https://github.com/nathan-sauer/DataRoute/issues/126)
* cancel a scheduled run a worker claims for a paused pipeline ([dd6121b](https://github.com/nathan-sauer/DataRoute/commit/dd6121b9bf377213c9af2ca10e1db3d3961b0459)), closes [#127](https://github.com/nathan-sauer/DataRoute/issues/127)
* cancel what the scheduler queued when a pipeline is paused ([518fd63](https://github.com/nathan-sauer/DataRoute/commit/518fd63a8fd1c0fb39d6309570ff52ca01bad0c4)), closes [#127](https://github.com/nathan-sauer/DataRoute/issues/127)
* replace a retry waiting out its backoff instead of refusing ([1a39239](https://github.com/nathan-sauer/DataRoute/commit/1a39239a27d0b6675e37de4908932b2fd51b169c)), closes [#126](https://github.com/nathan-sauer/DataRoute/issues/126)

## [0.9.2](https://github.com/nathan-sauer/DataRoute/compare/v0.9.1...v0.9.2) (2026-11-02)


### Bug fixes

* check a destination schema exists by its exact name again ([4cfd9ef](https://github.com/nathan-sauer/DataRoute/commit/4cfd9ef789ad8db6fe336e18005b27556b219068)), closes [#158](https://github.com/nathan-sauer/DataRoute/issues/158)
* compare places as their database compares names ([703bbf3](https://github.com/nathan-sauer/DataRoute/commit/703bbf38770afb46125e6d0d26cbeab823820334)), closes [#158](https://github.com/nathan-sauer/DataRoute/issues/158)
* find a SQL Server schema listed in another case at pre-flight ([4a24cd0](https://github.com/nathan-sauer/DataRoute/commit/4a24cd093a4ec18a457f6487059fc71e7961ef93)), closes [#158](https://github.com/nathan-sauer/DataRoute/issues/158)

## [0.9.1](https://github.com/nathan-sauer/DataRoute/compare/v0.9.0...v0.9.1) (2026-11-01)


### Bug fixes

* let a run be queued while a move holds its pipeline ([a88ca45](https://github.com/nathan-sauer/DataRoute/commit/a88ca452deb5700c08e88ecbdcf6d79f4ec34a0e)), closes [#161](https://github.com/nathan-sauer/DataRoute/issues/161)

## [0.9.0](https://github.com/nathan-sauer/DataRoute/compare/v0.8.0...v0.9.0) (2026-11-01)


### ⚠ BREAKING CHANGES

* migration 0033 adds the pipeline_slots table and records every existing pipeline in it. A replication slot left by a pipeline deleted before this upgrade is no longer dropped by DataRoute; drop it by hand with pg_drop_replication_slot.

### Bug fixes

* don't report a slot another cleanup dropped first ([a69fa43](https://github.com/nathan-sauer/DataRoute/commit/a69fa4394b76635186cf505d8bd909fcd7695a1d))
* drop only the replication slots this deployment made ([f40142c](https://github.com/nathan-sauer/DataRoute/commit/f40142cb20a194abfd3738baa3cb5a19c4952266))
* report a replication slot a delete or move couldn't drop ([724e9a1](https://github.com/nathan-sauer/DataRoute/commit/724e9a171a878bda8e4b97a0edce53821d45b757)), closes [#160](https://github.com/nathan-sauer/DataRoute/issues/160)
* **web:** show a pipeline delete that left something behind as done ([76f157b](https://github.com/nathan-sauer/DataRoute/commit/76f157bd89579aea91e175cc06ea3808be0aa6a7)), closes [#137](https://github.com/nathan-sauer/DataRoute/issues/137)

## [0.8.0](https://github.com/nathan-sauer/DataRoute/compare/v0.7.0...v0.8.0) (2026-10-31)


### ⚠ BREAKING CHANGES

* **api:** editing a connection's server, database, default schema or container now restarts the pipelines it moves from the beginning (a full re-read), requires pipelines:update when it does, and is refused while one of them has a run in progress. PATCH /connections/{id} answers with restarted and warnings.

### Features

* **web:** confirm a connection edit that restarts pipelines ([0a35d57](https://github.com/nathan-sauer/DataRoute/commit/0a35d578ee88d88e44fa12df31f07819d5e3fa7e)), closes [#130](https://github.com/nathan-sauer/DataRoute/issues/130)


### Bug fixes

* **api:** check a move's names, say when its restart deletes rows ([1161af9](https://github.com/nathan-sauer/DataRoute/commit/1161af910b162303e00479c3b1bdff30aaf9fd93)), closes [#130](https://github.com/nathan-sauer/DataRoute/issues/130)
* **api:** close the gaps Copilot found in restarting moved pipelines ([e59d4a3](https://github.com/nathan-sauer/DataRoute/commit/e59d4a303552d00e1144c0c12345ebee695c4494)), closes [#130](https://github.com/nathan-sauer/DataRoute/issues/130)
* **api:** close the gaps Copilot's second review found in moves ([dd8cc02](https://github.com/nathan-sauer/DataRoute/commit/dd8cc02b65a65d0aa0961dd5d30ed87e51e8a361)), closes [#130](https://github.com/nathan-sauer/DataRoute/issues/130)
* **api:** restart the pipelines a connection edit moves ([a6bf429](https://github.com/nathan-sauer/DataRoute/commit/a6bf429c4dfb73c272f8af077a1551263f9631d7)), closes [#130](https://github.com/nathan-sauer/DataRoute/issues/130)
* **web:** keep the connection form saving under StrictMode ([4b15af1](https://github.com/nathan-sauer/DataRoute/commit/4b15af10a8cb8eb4500d3ede8832a3bd7f74b244)), closes [#130](https://github.com/nathan-sauer/DataRoute/issues/130)

## [0.7.0](https://github.com/nathan-sauer/DataRoute/compare/v0.6.0...v0.7.0) (2026-10-30)


### ⚠ BREAKING CHANGES

* **api:** migration 0032 renames connections that share a name in one organization before adding the constraint: the oldest keeps the name and each later one takes the next free "name (n)". Run `alembic upgrade head` before starting the new API, and rename them as you like after.

### Bug fixes

* **api:** check organization, API key and role names as every other name ([196aa85](https://github.com/nathan-sauer/DataRoute/commit/196aa85bb46e2266f0e86a402333c7f4ef2d988d)), closes [#131](https://github.com/nathan-sauer/DataRoute/issues/131)
* **api:** give every connection in an organization its own name ([03dfd67](https://github.com/nathan-sauer/DataRoute/commit/03dfd67cea002fcdbaf2bacd28f7d2ad482feef4)), closes [#131](https://github.com/nathan-sauer/DataRoute/issues/131)
* **api:** make pre-flight refuse what create refuses ([156cc04](https://github.com/nathan-sauer/DataRoute/commit/156cc044676218278674a67994120d3a50aa10e0)), closes [#134](https://github.com/nathan-sauer/DataRoute/issues/134)
* **api:** trim names and refuse one blank or past its column ([e6bbc67](https://github.com/nathan-sauer/DataRoute/commit/e6bbc670a4d4f9457cc93abef036d83e4212d302)), closes [#131](https://github.com/nathan-sauer/DataRoute/issues/131)

## [0.6.0](https://github.com/nathan-sauer/DataRoute/compare/v0.5.1...v0.6.0) (2026-10-29)


### ⚠ BREAKING CHANGES

* migration 0031 lowercases every stored user email. If two users' emails differ only in case or surrounding spaces, the upgrade stops and names them; delete or rename all but one user of each, then upgrade again.

### Features

* let every user change their own password ([acd31e7](https://github.com/nathan-sauer/DataRoute/commit/acd31e7f08af979d23579cd73342dbde872f2bcb)), closes [#136](https://github.com/nathan-sauer/DataRoute/issues/136)


### Bug fixes

* treat an email's case and surrounding spaces as the same user ([e076460](https://github.com/nathan-sauer/DataRoute/commit/e0764602970e115781e72afe63b194511528bf7e))

## [0.5.1](https://github.com/nathan-sauer/DataRoute/compare/v0.5.0...v0.5.1) (2026-10-29)


### Bug fixes

* keep a run's pending pipeline update when a cleanup fails ([815ff5d](https://github.com/nathan-sauer/DataRoute/commit/815ff5d069c89bdd06e180cef66a084df7f46bb4)), closes [#123](https://github.com/nathan-sauer/DataRoute/issues/123)
* read a capped part's watermark again when its position can't be used ([d65af99](https://github.com/nathan-sauer/DataRoute/commit/d65af99efc3b17a14b0e4bcd719d5c68d5f1fcc5)), closes [#124](https://github.com/nathan-sauer/DataRoute/issues/124)

## [0.5.0](https://github.com/nathan-sauer/DataRoute/compare/v0.4.0...v0.5.0) (2026-10-29)


### Features

* find a Blob Storage folder's new files from the account's change feed ([f6e17a6](https://github.com/nathan-sauer/DataRoute/commit/f6e17a69702c0739d562c37b97add3bfbb7aece4))


### Performance

* list a Blob Storage folder in ranges at once ([67fa89e](https://github.com/nathan-sauer/DataRoute/commit/67fa89e100e197621a3cbefbc367efbab64b0121))
* set a Blob Storage pipeline up from a sample of its folder ([28d8b0c](https://github.com/nathan-sauer/DataRoute/commit/28d8b0c540d6906b9b65091b674a3e608613b270))

## [0.4.0](https://github.com/nathan-sauer/DataRoute/compare/v0.3.0...v0.4.0) (2026-10-28)


### ⚠ BREAKING CHANGES

* Blob Storage reads now fetch up to 8 files at once, opening up to 9 connections to the storage account per run. Set DATAROUTE_BLOB_READ_CONCURRENCY on the workers to tune it, or to 1 to read files one after another as before.
* migration 0030 adds pipelines.max_rows_per_run and pipelines.backfill; run it before starting the new API, worker and scheduler.
* migration 0029 merges source_configs and destination_configs into connections; every connection keeps its id and role. The API's connection field role ("source") is now roles (["source"]), on create, update and every response, and GET /connections/{id}/namespaces needs ?role= for a connection that is both.

### Features

* a connection can be a source, a destination or both ([c0a3fff](https://github.com/nathan-sauer/DataRoute/commit/c0a3ffff993e1210e3ac0b524cdcba796d749587))
* cap the rows an incremental run reads, carrying on in the next run ([3117337](https://github.com/nathan-sauer/DataRoute/commit/311733792440d336d7c54a5c1acfb3df07d7eb0e))


### Bug fixes

* renew a cloud credential's token during a long Blob Storage read ([b5c516a](https://github.com/nathan-sauer/DataRoute/commit/b5c516a1e937dfe4056e0b2b8329368107be695e))


### Performance

* fetch a Blob Storage folder's files at once, and list it once a run ([ddde1ff](https://github.com/nathan-sauer/DataRoute/commit/ddde1ffd0267c6a38e4501e45ee0087378d826c3))


### Design

* highlight table rows, Select options and chart bands in one lime ([99df5b8](https://github.com/nathan-sauer/DataRoute/commit/99df5b85c9841a39637b08994dfa24f45b2cafbd))

## [0.3.0](https://github.com/nathan-sauer/DataRoute/compare/v0.2.0...v0.3.0) (2026-10-28)


### ⚠ BREAKING CHANGES

* run the 0028 migration before starting the new images. It adds pipelines.type_change (STOP for every existing pipeline, which therefore behaves as before), pipelines.columns_not_in_source and pipeline_runs.schema_changes.
* run the 0027 migration before starting the new images. The API route PATCH /organisation is now PATCH /organization, the permission organisation:update is organization:update, a canceled run's status is CANCELED (was CANCELLED), and the dataroute_runs_finished_total and dataroute_run_duration_seconds outcome label value cancelled is now canceled. Update scripts and dashboards that use the old names.

### Features

* a pipeline can rebuild a column whose type changed ([50bffa8](https://github.com/nathan-sauer/DataRoute/commit/50bffa8d90f37935ed226001e066ef5b839b12a4))
* a pipeline can write a Delta table to Azure Blob Storage ([778b434](https://github.com/nathan-sauer/DataRoute/commit/778b4347742727705a1ffae22c74a2df492273ca))
* SQL Server and Azure SQL can be a destination ([ff5f1d0](https://github.com/nathan-sauer/DataRoute/commit/ff5f1d05a09ff36ec6c161027b1b18bea599e181))


### Bug fixes

* show a container's folder as its path, and keep the wizard's duplicate check ([b823992](https://github.com/nathan-sauer/DataRoute/commit/b8239927da28a8687beafb8b0d1ea57ee7997773))
* US English everywhere, organization included ([f58f28f](https://github.com/nathan-sauer/DataRoute/commit/f58f28ffbcb6713272fed6b2e4fddae477e19e36))

## [0.2.0](https://github.com/nathan-sauer/DataRoute/compare/v0.1.0...v0.2.0) (2026-10-27)


### Features

* connector icons beside connections and pipelines ([85e72b8](https://github.com/nathan-sauer/DataRoute/commit/85e72b8cde16e9ac169bae6b1a55385fd52b7226))
* show a file-based pipeline's file format in its icon ([47bc1cd](https://github.com/nathan-sauer/DataRoute/commit/47bc1cd84bedeeabf7206aa4dd6e54f274ee8519))


### Bug fixes

* keep Blob Storage's connection open and retry what fails in passing ([c9d0f62](https://github.com/nathan-sauer/DataRoute/commit/c9d0f629900e6fc97a7ca2cd37c41b484451dd21))

## 0.1.0 (2026-10-27)


### ⚠ BREAKING CHANGES

* a Blob Storage pipeline on a folder above a Delta table no longer reads the table's files. Under REPLACE or a delete strategy, the next run removes the rows that came from them; read the table as its own stream.

### Features

* read JSON files, filter files by name and read a whole container ([05ea9f2](https://github.com/nathan-sauer/DataRoute/commit/05ea9f28ed4115219498455e582f317db8450393))
* read JSON objects whole into a payload column ([5b1c596](https://github.com/nathan-sauer/DataRoute/commit/5b1c596443f5ce32d50a7890268aac968ebccfc2))
* versioned releases with release-please and published images ([540a009](https://github.com/nathan-sauer/DataRoute/commit/540a009f8e35c3a3fcc045c4564ff2c1d10f8698))


### Bug fixes

* say when a source has no tables, instead of showing nothing ([5441583](https://github.com/nathan-sauer/DataRoute/commit/54415838a73ec1b2ff3d648cc89e7c0f9498f72d))
* start the first release at 0.1.0 and list each change once ([352f771](https://github.com/nathan-sauer/DataRoute/commit/352f771b79b0ccf949f0e59abb00222a71e6383d))
