"""Inspection-lead review workflow: find Austin food facilities the catalog lacks.

Local, file-in/file-out tooling. It reads the public inspection, permit, OSM,
Overture and Foursquare files under ``var/Data`` plus a read-only extract of
the Helios catalog, and writes a review CSV and Bronze-shaped staging files.
It never writes Bronze, Identity or menu rows; ingestion of the staged files is
the separate, ADR-gated step described in the proposal ADR.
"""
