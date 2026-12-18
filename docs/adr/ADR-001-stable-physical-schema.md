# ADR-001: Stable physical schema with evolving semantic ontology

Status: accepted

The PostgreSQL schema remains stable while classes, predicates, constraints, aliases, and inheritance evolve as data. MCP cannot create tables or execute DDL. This preserves operational stability and lets semantic coverage grow without schema migration for every domain concept.

**Clarification (see [ADR-014](ADR-014-ulkm-vs-operational-tables.md)):** this ADR
forbids proliferating **semantic / domain-knowledge** tables. It does not forbid
ADR-reviewed **functional extension** or **control-plane** tables that reference
entities for operational discovery and durable operations.
