"""The layout of the SQLite schedule file. The builder writes it and the repository reads it."""

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE stations (id TEXT PRIMARY KEY, name TEXT);
CREATE TABLE lines (id TEXT PRIMARY KEY, name TEXT);
CREATE TABLE services (service_id TEXT PRIMARY KEY, weekdays TEXT, start_date TEXT, end_date TEXT);
CREATE TABLE service_exceptions (service_id TEXT, date TEXT, added INTEGER);
CREATE TABLE departures (
    trip_id TEXT, service_id TEXT, line_id TEXT, train_number TEXT, direction TEXT,
    headsign TEXT, station_id TEXT, stop_sequence INTEGER, departure_time TEXT, terminates INTEGER
);
CREATE INDEX departures_by_station ON departures (station_id, service_id);
CREATE INDEX departures_by_trip ON departures (trip_id);
CREATE INDEX departures_by_train ON departures (train_number);
"""
# meta holds schema_version and published_at (ISO 8601 with offset), and agency_names (one per line)
# when the schedule's agency.txt names any. A file without agency_names is still read.
# services.weekdays lists the weekdays a service runs, Monday as 0, such as "01234".
# Dates are ISO 8601 (YYYY-MM-DD). departure_time is a GTFS time and may pass 24:00:00.
