# Tests

`pytest` runs everything that needs no server.

`test_real_server.py` needs a throwaway iRODS server on `127.0.0.1:1247` with zone
`tempZone` and user `tester` / `testerpw`, and runs when `MANGO_TEST_IRODS=1` is set.
It cuts the connection on purpose and deletes files: never point it at ManGO. It was
developed against iRODS 4.3.4 on Ubuntu 22.04 in WSL (packages.irods.org, set up
with `/var/lib/irods/packaging/localhost_setup_postgres.input`).
