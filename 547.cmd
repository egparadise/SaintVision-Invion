      docker exec fixture psql -X -U postgres -d postgres -v ON_ERROR_STOP=1 -Atqc "SELECT pg_database_size(current_database()),current_setting('data_directory'),pg_is_in_recovery()"
