# Vendored Microsoft Fabric / Power BI JSON schemas

These files are unmodified copies of the JSON schemas Microsoft publishes at
`https://developer.microsoft.com/json-schemas/fabric/` (source repository:
https://github.com/microsoft/json-schemas). That repository's license terms apply to these files.
The MailGate MIT license does not cover them.

They are vendored so that `mailgate.powerbi.verify` can validate generated Power BI projects offline.
The folder layout mirrors the server paths, so relative `$ref`s resolve from disk.

To refresh or bump versions, edit the pinned versions in `scripts/fetch_pbir_schemas.py` and run:

```bash
python scripts/fetch_pbir_schemas.py
```

| Schema | Version | Validates |
|---|---|---|
| pbip/pbipProperties | 1.0.0 | `*.pbip` |
| item/semanticModel/definitionProperties | 1.0.0 | `definition.pbism` |
| item/report/definitionProperties | 2.0.0 | `definition.pbir` |
| item/report/definition/versionMetadata | 1.0.0 | `definition/version.json` |
| item/report/definition/report | 3.3.0 | `definition/report.json` |
| item/report/definition/pagesMetadata | 1.1.0 | `definition/pages/pages.json` |
| item/report/definition/page | 2.1.0 | `pages/<page>/page.json` |
| item/report/definition/visualContainer | 2.13.0 | `visuals/<visual>/visual.json` |

Plus the sub-schemas they reference: semanticQuery 1.4.0, visualConfiguration 2.8.0, filterConfiguration 1.3.0 and formattingObjectDefinitions 1.5.0.
