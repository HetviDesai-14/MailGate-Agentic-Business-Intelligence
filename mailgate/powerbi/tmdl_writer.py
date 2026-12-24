"""Serialise a SemanticModel to a TMDL definition folder (one file per table).

Layout written (inside <Name>.SemanticModel/definition/):
    database.tmdl, model.tmdl, expressions.tmdl, relationships.tmdl, tables/<Table>.tmdl
Indentation is tabs; multi-line expressions are indented two levels below their property,
matching what Power BI Desktop writes.
"""
from __future__ import annotations

import re

from .ids import lineage_tag
from .model import Column, Measure, Relationship, SemanticModel, Table

COMPATIBILITY_LEVEL = 1600  # confirmed/adjusted during the Desktop PoC (see docs/poc_findings.md)
SERVER_PARAM = "MG_Server"
DATABASE_PARAM = "MG_Database"

_SIMPLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Names that collide with TMDL object keywords or common DAX functions: always quote (quoting is always legal).
_ALWAYS_QUOTE = {"date", "table", "column", "measure", "model", "database", "partition", "relationship",
                 "expression", "role", "perspective", "culture", "year", "month", "day", "time", "true", "false"}


def tmdl_name(name: str) -> str:
    """Quote a TMDL object name when it is not a simple identifier or is keyword-like."""
    if _SIMPLE_NAME.match(name) and name.lower() not in _ALWAYS_QUOTE:
        return name
    return "'" + name.replace("'", "''") + "'"


def dax_table(name: str) -> str:
    """Always-quoted DAX table reference (safe for reserved words like Date)."""
    return "'" + name.replace("'", "''") + "'"


def dax_column(table: str, column: str) -> str:
    return f"{dax_table(table)}[{column.replace(']', ']]')}]"


def _m_string(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _expression_block(indent: int, header: str, expression: str) -> list[str]:
    """`header = expr` on one line, or `header =` followed by lines indented two levels deeper."""
    lines = expression.strip("\n").splitlines()
    if len(lines) == 1:
        return ["\t" * indent + f"{header} = {lines[0].strip()}"]
    body = "\t" * (indent + 2)
    return ["\t" * indent + f"{header} ="] + [body + ln.rstrip() for ln in lines]


# ------------------------------------------------------------------ files


def database_tmdl() -> str:
    return f"database\n\tcompatibilityLevel: {COMPATIBILITY_LEVEL}\n"


def model_tmdl(model: SemanticModel) -> str:
    query_order = [SERVER_PARAM, DATABASE_PARAM] + [t.name for t in model.tables if not t.is_calculated]
    order_json = "[" + ",".join(f'"{n}"' for n in query_order) + "]"
    out = [
        "model Model",
        f"\tculture: {model.culture}",
        "\tdefaultPowerBIDataSourceVersion: powerBI_V3",
        f"\tsourceQueryCulture: {model.culture}",
        "\tdataAccessOptions",
        "\t\tlegacyRedirects",
        "\t\treturnErrorValuesAsNull",
        "",
        f"annotation PBI_QueryOrder = {order_json}",
        "",
        "annotation __PBI_TimeIntelligenceEnabled = 0",
        "",
    ]
    for t in model.tables:
        out += [f"ref table {tmdl_name(t.name)}", ""]
    return "\n".join(out)


def expressions_tmdl(model: SemanticModel) -> str:
    out = []
    for name, value in ((SERVER_PARAM, model.server), (DATABASE_PARAM, model.database)):
        out += [
            f'expression {name} = {_m_string(value)} meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]',
            f"\tlineageTag: {lineage_tag(model.name, 'expr', name)}",
            "",
            "\tannotation PBI_ResultType = Text",
            "",
        ]
    return "\n".join(out)


def relationships_tmdl(model: SemanticModel) -> str:
    out = []
    for r in model.relationships:
        out.append(f"relationship {relationship_id(model, r)}")
        if not r.active:
            out.append("\tisActive: false")
        out.append(f"\tfromColumn: {tmdl_name(r.from_table)}.{tmdl_name(r.from_column)}")
        out.append(f"\ttoColumn: {tmdl_name(r.to_table)}.{tmdl_name(r.to_column)}")
        out.append("")
    return "\n".join(out)


def relationship_id(model: SemanticModel, r: Relationship) -> str:
    return lineage_tag(model.name, "rel", r.from_table, r.from_column, r.to_table, r.to_column)


def table_tmdl(model: SemanticModel, table: Table) -> str:
    out = [f"table {tmdl_name(table.name)}"]
    if table.hidden:
        out.append("\tisHidden")
    if table.data_category:
        out.append(f"\tdataCategory: {table.data_category}")
    out += [f"\tlineageTag: {lineage_tag(model.name, 'table', table.name)}", ""]
    for m in table.measures:
        out += _measure_lines(model, table, m) + [""]
    for c in table.columns:
        out += _column_lines(model, table, c) + [""]
    out += _partition_lines(model, table) + [""]
    out += ["\tannotation PBI_ResultType = Table", ""]
    return "\n".join(out)


def _measure_lines(model: SemanticModel, table: Table, m: Measure) -> list[str]:
    out = _expression_block(1, f"measure {tmdl_name(m.name)}", m.expression)
    if m.format_string:
        out.append(f"\t\tformatString: {m.format_string}")
    if m.display_folder:
        out.append(f"\t\tdisplayFolder: {m.display_folder}")
    out.append(f"\t\tlineageTag: {lineage_tag(model.name, 'measure', table.name, m.name)}")
    return out


def _column_lines(model: SemanticModel, table: Table, c: Column) -> list[str]:
    header = f"column {tmdl_name(c.name)}"
    out = _expression_block(1, header, c.expression) if c.expression else ["\t" + header]
    out.append(f"\t\tdataType: {c.data_type}")
    if table.is_calculated and c.source_column and not c.expression:
        out.append("\t\tisNameInferred")
    if c.hidden:
        out.append("\t\tisHidden")
    if c.is_key:
        out.append("\t\tisKey")
    if c.format_string:
        out.append(f"\t\tformatString: {c.format_string}")
    if c.data_category:
        out.append(f"\t\tdataCategory: {c.data_category}")
    out.append(f"\t\tlineageTag: {lineage_tag(model.name, 'column', table.name, c.name)}")
    out.append(f"\t\tsummarizeBy: {c.summarize_by}")
    if c.source_column and not c.expression:
        src = f"[{c.source_column}]" if table.is_calculated else c.source_column
        out.append(f"\t\tsourceColumn: {src}")
    if c.sort_by_column:
        out.append(f"\t\tsortByColumn: {tmdl_name(c.sort_by_column)}")
    out.append("")
    out.append("\t\tannotation SummarizationSetBy = Automatic")
    if c.data_type == "dateTime" and not table.is_calculated:
        out.append("")
        out.append("\t\tannotation UnderlyingDateTimeDataType = Date")
    return out


def _partition_lines(model: SemanticModel, table: Table) -> list[str]:
    if table.is_calculated:
        out = [f"\tpartition {tmdl_name(table.name)} = calculated", "\t\tmode: import"]
        out += _expression_block(2, "source", table.calculated_expression or "")
        return out
    sql_table = table.sql_table or table.name
    cols = ", ".join(_m_string(c.source_column) for c in table.columns if c.source_column and not c.expression)
    m = (
        "let\n"
        f"    Source = Sql.Database({SERVER_PARAM}, {DATABASE_PARAM}),\n"
        f"    Data = Source{{[Schema={_m_string(table.sql_schema)},Item={_m_string(sql_table)}]}}[Data],\n"
        f"    Selected = Table.SelectColumns(Data, {{{cols}}})\n"
        "in\n"
        "    Selected"
    )
    out = [f"\tpartition {tmdl_name(table.name)} = m", "\t\tmode: import"]
    out += _expression_block(2, "source", m)
    return out


def render(model: SemanticModel) -> dict[str, str]:
    """Return {relative path inside definition/: file text}."""
    files = {
        "database.tmdl": database_tmdl(),
        "model.tmdl": model_tmdl(model),
        "expressions.tmdl": expressions_tmdl(model),
    }
    if model.relationships:
        files["relationships.tmdl"] = relationships_tmdl(model)
    for t in model.tables:
        files[f"tables/{t.name}.tmdl"] = table_tmdl(model, t)
    return files
