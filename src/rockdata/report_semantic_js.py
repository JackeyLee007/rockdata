SEMANTIC_JS = r"""
  // ================= semantic overlay editing =================
  var SEM_DEFAULTS = (DATA && DATA.defaults) || {
    datasource: "spark_catalog", catalog: "spark_catalog", schema: "default"
  };
  var SEM_CATALOG_ALIASES = {
    hive: "spark_catalog",
    spark_catalog: "spark_catalog",
    ts_bigdata_dlf: "spark_catalog"
  };
  var SEM_DRAFT_KEY = "rockdata-semantic-draft:" +
    String((window.location && window.location.pathname) || "report.html");
  var SEM = null;
  var SEM_BASELINE = null;
  var SEM_EDIT = null;
  var SEM_PENDING_DRAFT = null;
  var SEM_DIALOG_FILES = [];
  var SEM_SYNC_TABLE = null;
  var SEM_SYNC_TASK = null;
  var SEM_MESSAGE = "";

  function semClone(value) {
    return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  }
  function semEmptyState() {
    return {
      semantic: { tables: {}, transforms: [], synonyms: [] },
      canonical: { canonical_fields: [] },
      relationships: { relationships: [] }
    };
  }
  function semNormCatalog(catalog) {
    var lower = String(catalog || "").toLowerCase();
    return SEM_CATALOG_ALIASES[lower] || lower;
  }
  function semNormTableRef(raw) {
    if (typeof raw !== "string") { throw new Error("table reference must be a string"); }
    var parts = raw.trim().split(".").map(function (p) { return p.trim().toLowerCase(); });
    if (parts.some(function (p) { return !p; })) {
      throw new Error("invalid table reference: " + raw);
    }
    if (parts.length === 2) {
      parts = [SEM_DEFAULTS.datasource, SEM_DEFAULTS.catalog].concat(parts);
    } else if (parts.length === 3) {
      parts = [SEM_DEFAULTS.datasource].concat(parts);
    } else if (parts.length !== 4) {
      throw new Error("invalid table reference: " + raw);
    }
    parts[1] = semNormCatalog(parts[1]);
    return parts.join(".");
  }
  function semNormColumn(raw) {
    var name = String(raw == null ? "" : raw).trim().toLowerCase();
    if (name.length >= 2 && name[0] === name[name.length - 1] &&
        (name[0] === '"' || name[0] === "`")) {
      name = name.slice(1, -1);
    }
    if (!name) { throw new Error("empty column name"); }
    return name;
  }
  function semNormFieldRef(raw) {
    if (typeof raw !== "string") { throw new Error("field reference must be a string"); }
    var text = raw.trim();
    var idx = text.lastIndexOf(".");
    if (idx <= 0 || idx === text.length - 1) {
      throw new Error("invalid field reference: " + raw);
    }
    return semNormTableRef(text.slice(0, idx)) + "." + semNormColumn(text.slice(idx + 1));
  }
  function semValidSource(value, where) {
    if (value !== "human" && value !== "llm") {
      throw new Error(where + ": source must be human or llm");
    }
    return value;
  }
  function semRequireMapping(value, where) {
    if (value === null || value === undefined) { return {}; }
    if (typeof value !== "object" || Array.isArray(value)) {
      throw new Error(where + " must be a mapping");
    }
    return value;
  }
  function semRequireList(value, where) {
    if (value === null || value === undefined) { return []; }
    if (!Array.isArray(value)) { throw new Error(where + " must be a list"); }
    return value;
  }
  function semStringField(value, where) {
    if (value === null || value === undefined) { return ""; }
    if (typeof value !== "string") { throw new Error(where + " must be a string"); }
    return value;
  }
  function semNormalizeState(raw) {
    var out = semEmptyState();
    if (!raw || typeof raw !== "object") { return out; }
    var semantic = semRequireMapping(raw.semantic, "semantic");
    var tables = semRequireMapping(semantic.tables, "semantic.tables");
    Object.keys(tables).forEach(function (ref) {
      var tableId = semNormTableRef(ref);
      var entry = semRequireMapping(tables[ref], "semantic.tables." + ref);
      var outEntry = {};
      if ("description" in entry || "source" in entry) {
        outEntry.description = semStringField(
          entry.description, "semantic.tables." + ref + ".description"
        );
        outEntry.source = semValidSource(
          entry.source === undefined ? "human" : entry.source,
          "semantic.tables." + ref + ".source"
        );
      }
      var columns = semRequireMapping(entry.columns, "semantic.tables." + ref + ".columns");
      var outColumns = {};
      Object.keys(columns).forEach(function (colRef) {
        var column = semNormColumn(colRef);
        var cEntry = semRequireMapping(
          columns[colRef], "semantic.tables." + ref + ".columns." + colRef
        );
        if ("description" in cEntry || "source" in cEntry) {
          outColumns[column] = {
            description: semStringField(cEntry.description, "column description"),
            source: semValidSource(
              cEntry.source === undefined ? "human" : cEntry.source,
              "semantic.tables." + ref + ".columns." + colRef + ".source"
            )
          };
        }
      });
      if (Object.keys(outColumns).length) { outEntry.columns = outColumns; }
      if (outEntry.description !== undefined || outEntry.columns) {
        out.semantic.tables[tableId] = outEntry;
      }
    });
    semRequireList(semantic.transforms, "semantic.transforms").forEach(function (item) {
      var t = semRequireMapping(item, "semantic.transforms item");
      out.semantic.transforms.push({
        from: semNormFieldRef(t.from),
        to: semNormFieldRef(t.to),
        description: semStringField(t.description, "transform.description"),
        source: semValidSource(
          t.source === undefined ? "human" : t.source, "transform.source"
        )
      });
    });
    semRequireList(semantic.synonyms, "semantic.synonyms").forEach(function (item) {
      var s = semRequireMapping(item, "semantic.synonyms item");
      var fields = semRequireList(s.fields, "synonym.fields").map(semNormFieldRef);
      if (!fields.length) { throw new Error("synonym.fields must not be empty"); }
      out.semantic.synonyms.push({
        fields: fields,
        reason: semStringField(s.reason, "synonym.reason")
      });
    });
    var canonical = semRequireMapping(raw.canonical, "canonical");
    semRequireList(canonical.canonical_fields, "canonical.canonical_fields").forEach(function (item) {
      var d = semRequireMapping(item, "canonical_fields item");
      if (d.field === undefined || d.field === null) {
        throw new Error("canonical entry missing 'field'");
      }
      out.canonical.canonical_fields.push({
        field: semNormFieldRef(d.field),
        aliases: semRequireList(d.aliases, "canonical.aliases").map(semNormFieldRef),
        reason: semStringField(d.reason, "canonical.reason")
      });
    });
    var relationships = semRequireMapping(raw.relationships, "relationships");
    semRequireList(relationships.relationships, "relationships.relationships").forEach(function (item) {
      var r = semRequireMapping(item, "relationships item");
      ["name", "models", "join_type", "condition"].forEach(function (key) {
        if (r[key] === undefined || r[key] === null) {
          throw new Error("relationship missing '" + key + "'");
        }
      });
      var models = semRequireList(r.models, "relationship.models");
      if (models.length !== 2 || !models.every(function (m) { return typeof m === "string" && m; })) {
        throw new Error("relationship.models must be exactly two non-empty strings");
      }
      out.relationships.relationships.push({
        name: semStringField(r.name, "relationship.name"),
        models: models.slice(),
        join_type: semStringField(r.join_type, "relationship.join_type"),
        condition: semStringField(r.condition, "relationship.condition")
      });
    });
    return out;
  }
  function semSafeNormalize(raw) {
    try { return semNormalizeState(raw); }
    catch (err) { return semEmptyState(); }
  }

  // ---------- minimal YAML parser for overlay files ----------
  function semYamlError(line, message) {
    var err = new Error(message + " (line " + line + ")");
    err.line = line;
    return err;
  }
  function semFindKeyColon(text) {
    var quote = null;
    var depth = 0;
    for (var i = 0; i < text.length; i++) {
      var ch = text[i];
      if (quote) {
        if (quote === '"' && ch === "\\") { i++; continue; }
        if (ch === quote) {
          if (quote === "'" && text[i + 1] === "'") { i++; continue; }
          quote = null;
        }
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === "[" || ch === "{") {
        depth++;
      } else if (ch === "]" || ch === "}") {
        depth--;
      } else if (ch === ":" && depth === 0 &&
                 (i === text.length - 1 || /\s/.test(text[i + 1]))) {
        return i;
      }
    }
    return -1;
  }
  function semSplitTopLevel(text, separator) {
    var parts = [];
    var quote = null;
    var depth = 0;
    var start = 0;
    for (var i = 0; i < text.length; i++) {
      var ch = text[i];
      if (quote) {
        if (quote === '"' && ch === "\\") { i++; continue; }
        if (ch === quote) {
          if (quote === "'" && text[i + 1] === "'") { i++; continue; }
          quote = null;
        }
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === "[" || ch === "{") {
        depth++;
      } else if (ch === "]" || ch === "}") {
        depth--;
      } else if (ch === separator && depth === 0) {
        parts.push(text.slice(start, i));
        start = i + 1;
      }
    }
    parts.push(text.slice(start));
    return parts;
  }
  function semStripComment(text) {
    var quote = null;
    for (var i = 0; i < text.length; i++) {
      var ch = text[i];
      if (quote) {
        if (quote === '"' && ch === "\\") { i++; continue; }
        if (ch === quote) {
          if (quote === "'" && text[i + 1] === "'") { i++; continue; }
          quote = null;
        }
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === "#" && (i === 0 || /\s/.test(text[i - 1]))) {
        return text.slice(0, i).replace(/\s+$/, "");
      }
    }
    return text.replace(/\s+$/, "");
  }
  function parseYaml(text) {
    var raw = String(text == null ? "" : text).replace(/^\uFEFF/, "").split(/\r?\n/);
    var pos = 0;
    function indentOf(line, lineNo) {
      var i = 0;
      while (i < line.length && line[i] === " ") { i++; }
      if (line[i] === "\t") { throw semYamlError(lineNo, "tab indentation not supported"); }
      return i;
    }
    function skipIgnorable() {
      while (pos < raw.length) {
        var s = raw[pos].trim();
        if (!s || s[0] === "#") { pos++; continue; }
        break;
      }
    }
    function parseScalarText(text) {
      var s = semStripComment(text).trim();
      if (!s) { return ""; }
      if (s[0] === '"') {
        try { return JSON.parse(s); }
        catch (err) { throw semYamlError(pos + 1, "invalid double-quoted string"); }
      }
      if (s[0] === "'") {
        if (s.length < 2 || s[s.length - 1] !== "'") {
          throw semYamlError(pos + 1, "unterminated single-quoted string");
        }
        return s.slice(1, -1).replace(/''/g, "'");
      }
      if (s === "[]") { return []; }
      if (s === "{}") { return {}; }
      if (s[0] === "[") {
        if (s[s.length - 1] !== "]") { throw semYamlError(pos + 1, "unterminated inline list"); }
        var inner = s.slice(1, -1);
        if (!inner.trim()) { return []; }
        return semSplitTopLevel(inner, ",").map(function (part) {
          if (!part.trim()) { return ""; }
          return parseScalarText(part);
        });
      }
      if (s[0] === "{") {
        if (s[s.length - 1] !== "}") { throw semYamlError(pos + 1, "unterminated inline mapping"); }
        var body = s.slice(1, -1);
        var obj = {};
        if (!body.trim()) { return obj; }
        semSplitTopLevel(body, ",").forEach(function (part) {
          if (!part.trim()) { return; }
          var colon = semFindKeyColon(part.trim());
          if (colon < 0) { throw semYamlError(pos + 1, "invalid inline mapping entry"); }
          var keyText = part.trim().slice(0, colon).trim();
          var valText = part.trim().slice(colon + 1).trim();
          obj[parseScalarText(keyText)] = parseScalarText(valText);
        });
        return obj;
      }
      if (s === "true") { return true; }
      if (s === "false") { return false; }
      if (s === "null" || s === "~") { return null; }
      return s;
    }
    function parseBlockScalar(parentIndent, folded, chomp) {
      var lines = [];
      var blockIndent = null;
      while (pos < raw.length) {
        var line = raw[pos];
        if (line.trim() === "") { lines.push(""); pos++; continue; }
        var ind = indentOf(line, pos + 1);
        if (ind <= parentIndent) { break; }
        if (blockIndent === null) { blockIndent = ind; }
        lines.push(line.slice(Math.min(blockIndent, line.length)));
        pos++;
      }
      while (lines.length && lines[lines.length - 1] === "") { lines.pop(); }
      var joined = lines.join(folded ? " " : "\n");
      if (chomp !== "-") { joined += "\n"; }
      return joined;
    }
    function parseNode(minIndent) {
      skipIgnorable();
      if (pos >= raw.length) { return null; }
      var line = raw[pos];
      var ind = indentOf(line, pos + 1);
      if (ind < minIndent) { return null; }
      var content = line.slice(ind);
      if (content === "-" || content.slice(0, 2) === "- ") { return parseSequence(ind); }
      return parseMapping(ind);
    }
    function setMapValue(obj, key, rest, indent) {
      if (rest && rest[0] !== "#") {
        if (rest[0] === "|" || rest[0] === ">") {
          var header = semStripComment(rest);
          var chomp = header.indexOf("-") >= 0 ? "-" : "";
          obj[key] = parseBlockScalar(indent, header[0] === ">", chomp);
          return;
        }
        obj[key] = parseScalarText(rest);
        return;
      }
      var before = pos;
      skipIgnorable();
      if (pos >= raw.length || indentOf(raw[pos], pos + 1) <= indent) {
        pos = before;
        skipIgnorable();
        obj[key] = null;
        return;
      }
      obj[key] = parseNode(indent + 1);
    }
    function parseMapEntry(obj, content, indent) {
      var colon = semFindKeyColon(content);
      if (colon < 0) { throw semYamlError(pos + 1, "expected 'key: value'"); }
      var key = parseScalarText(content.slice(0, colon).trim());
      if (typeof key !== "string") { key = String(key); }
      var rest = content.slice(colon + 1).trim();
      pos++;
      setMapValue(obj, key, rest, indent);
    }
    function parseMapping(indent) {
      var obj = {};
      while (true) {
        skipIgnorable();
        if (pos >= raw.length) { break; }
        var line = raw[pos];
        var ind = indentOf(line, pos + 1);
        if (ind < indent) { break; }
        if (ind > indent) { throw semYamlError(pos + 1, "unexpected indentation"); }
        var content = line.slice(ind);
        if (content === "-" || content.slice(0, 2) === "- ") { break; }
        parseMapEntry(obj, content, ind);
      }
      return obj;
    }
    function parseSequence(indent) {
      var arr = [];
      while (true) {
        skipIgnorable();
        if (pos >= raw.length) { break; }
        var line = raw[pos];
        var ind = indentOf(line, pos + 1);
        if (ind < indent) { break; }
        if (ind > indent) { throw semYamlError(pos + 1, "unexpected indentation"); }
        var content = line.slice(ind);
        if (!(content === "-" || content.slice(0, 2) === "- ")) { break; }
        var rest = content === "-" ? "" : content.slice(2).trim();
        pos++;
        if (!rest) {
          arr.push(parseNode(indent + 1));
        } else if (rest[0] === "|" || rest[0] === ">") {
          var header = semStripComment(rest);
          arr.push(parseBlockScalar(indent, header[0] === ">", header.indexOf("-") >= 0 ? "-" : ""));
        } else if (semFindKeyColon(rest) >= 0) {
          var obj = {};
          var colon = semFindKeyColon(rest);
          var key = parseScalarText(rest.slice(0, colon).trim());
          if (typeof key !== "string") { key = String(key); }
          var valueRest = rest.slice(colon + 1).trim();
          setMapValue(obj, key, valueRest, indent + 2);
          while (true) {
            skipIgnorable();
            if (pos >= raw.length) { break; }
            var nextLine = raw[pos];
            var nextIndent = indentOf(nextLine, pos + 1);
            if (nextIndent <= indent) { break; }
            var nextContent = nextLine.slice(nextIndent);
            if (nextContent === "-" || nextContent.slice(0, 2) === "- ") { break; }
            if (nextIndent !== indent + 2) {
              throw semYamlError(pos + 1, "unexpected indentation in sequence item");
            }
            parseMapEntry(obj, nextContent, nextIndent);
          }
          arr.push(obj);
        } else {
          arr.push(parseScalarText(rest));
        }
      }
      return arr;
    }
    skipIgnorable();
    if (pos >= raw.length) { return {}; }
    var firstIndent = indentOf(raw[pos], pos + 1);
    var root = parseNode(firstIndent);
    skipIgnorable();
    if (pos < raw.length) { throw semYamlError(pos + 1, "unexpected trailing content"); }
    return root === null ? {} : root;
  }

  // ---------- YAML serialization (normalized, full 4-part ids) ----------
  function semQuote(value) {
    return JSON.stringify(String(value == null ? "" : value));
  }
  function semSerializeSemantic(state) {
    var sem = (state && state.semantic) || {};
    var lines = [];
    var tables = sem.tables || {};
    var tableIds = Object.keys(tables).sort();
    if (!tableIds.length) {
      lines.push("tables: {}");
    } else {
      lines.push("tables:");
      tableIds.forEach(function (tableId) {
        var entry = tables[tableId] || {};
        lines.push("  " + semQuote(tableId) + ":");
        if (entry.description !== undefined) {
          lines.push("    description: " + semQuote(entry.description));
          lines.push("    source: " + semQuote(entry.source || "human"));
        }
        var columns = entry.columns || {};
        var colNames = Object.keys(columns).sort();
        if (colNames.length) {
          lines.push("    columns:");
          colNames.forEach(function (column) {
            var col = columns[column] || {};
            lines.push("      " + semQuote(column) + ":");
            lines.push("        description: " + semQuote(col.description));
            lines.push("        source: " + semQuote(col.source || "human"));
          });
        }
      });
    }
    var transforms = (sem.transforms || []).slice().sort(function (a, b) {
      return (a.from + "\u0000" + a.to) < (b.from + "\u0000" + b.to) ? -1 : 1;
    });
    if (!transforms.length) {
      lines.push("transforms: []");
    } else {
      lines.push("transforms:");
      transforms.forEach(function (t) {
        lines.push("  - from: " + semQuote(t.from));
        lines.push("    to: " + semQuote(t.to));
        lines.push("    description: " + semQuote(t.description));
        lines.push("    source: " + semQuote(t.source || "human"));
      });
    }
    var synonyms = (sem.synonyms || []).slice().sort(function (a, b) {
      return a.fields.slice().sort().join("|") < b.fields.slice().sort().join("|") ? -1 : 1;
    });
    if (!synonyms.length) {
      lines.push("synonyms: []");
    } else {
      lines.push("synonyms:");
      synonyms.forEach(function (group) {
        lines.push("  - fields:");
        (group.fields || []).forEach(function (field) {
          lines.push("      - " + semQuote(field));
        });
        lines.push("    reason: " + semQuote(group.reason || ""));
      });
    }
    return lines.join("\n") + "\n";
  }
  function semSerializeCanonical(state) {
    var decls = (state && state.canonical && state.canonical.canonical_fields) || [];
    var sorted = decls.slice().sort(function (a, b) {
      return a.field < b.field ? -1 : (a.field > b.field ? 1 : 0);
    });
    if (!sorted.length) { return "canonical_fields: []\n"; }
    var lines = ["canonical_fields:"];
    sorted.forEach(function (d) {
      lines.push("  - field: " + semQuote(d.field));
      if (d.aliases && d.aliases.length) {
        lines.push("    aliases:");
        d.aliases.forEach(function (alias) { lines.push("      - " + semQuote(alias)); });
      } else {
        lines.push("    aliases: []");
      }
      lines.push("    reason: " + semQuote(d.reason || ""));
    });
    return lines.join("\n") + "\n";
  }
  function semSerializeRelationships(state) {
    var rels = (state && state.relationships && state.relationships.relationships) || [];
    var sorted = rels.slice().sort(function (a, b) {
      return a.name < b.name ? -1 : (a.name > b.name ? 1 : 0);
    });
    if (!sorted.length) { return "relationships: []\n"; }
    var lines = ["relationships:"];
    sorted.forEach(function (r) {
      lines.push("  - name: " + semQuote(r.name));
      lines.push("    models:");
      (r.models || []).forEach(function (m) { lines.push("      - " + semQuote(m)); });
      lines.push("    join_type: " + semQuote(r.join_type));
      lines.push("    condition: " + semQuote(r.condition));
    });
    return lines.join("\n") + "\n";
  }
  function semAllFiles(state) {
    return [
      { name: "semantic.yaml", content: semSerializeSemantic(state) },
      { name: "canonical.yaml", content: semSerializeCanonical(state) },
      { name: "relationships.yaml", content: semSerializeRelationships(state) }
    ];
  }

  // ---------- flatten / diff / three-way merge ----------
  function semFlatten(state) {
    var flat = {
      tables: {}, columns: {}, transforms: {},
      synonyms: {}, canonical: {}, relationships: {}
    };
    var sem = (state && state.semantic) || {};
    Object.keys(sem.tables || {}).forEach(function (tableId) {
      var entry = sem.tables[tableId] || {};
      if (entry.description !== undefined) {
        flat.tables[tableId] = {
          description: entry.description,
          source: entry.source || "human"
        };
      }
      Object.keys(entry.columns || {}).forEach(function (column) {
        var c = entry.columns[column] || {};
        flat.columns[tableId + "." + column] = {
          description: c.description,
          source: c.source || "human"
        };
      });
    });
    (sem.transforms || []).forEach(function (t) {
      flat.transforms[t.from + "\u0000" + t.to] = {
        from: t.from, to: t.to, description: t.description, source: t.source || "human"
      };
    });
    (sem.synonyms || []).forEach(function (group) {
      var key = group.fields.slice().sort().join("|");
      flat.synonyms[key] = { fields: group.fields.slice(), reason: group.reason || "" };
    });
    var canonical = (state && state.canonical && state.canonical.canonical_fields) || [];
    canonical.forEach(function (d) {
      flat.canonical[d.field] = {
        field: d.field, aliases: (d.aliases || []).slice(), reason: d.reason || ""
      };
    });
    var relationships = (state && state.relationships && state.relationships.relationships) || [];
    relationships.forEach(function (r) {
      flat.relationships[r.name] = {
        name: r.name, models: (r.models || []).slice(),
        join_type: r.join_type, condition: r.condition
      };
    });
    return flat;
  }
  function semUnflatten(flat) {
    var out = semEmptyState();
    Object.keys(flat.tables).sort().forEach(function (tableId) {
      var entry = out.semantic.tables[tableId] || {};
      entry.description = flat.tables[tableId].description;
      entry.source = flat.tables[tableId].source || "human";
      out.semantic.tables[tableId] = entry;
    });
    Object.keys(flat.columns).sort().forEach(function (fieldKey) {
      var idx = fieldKey.lastIndexOf(".");
      var tableId = fieldKey.slice(0, idx);
      var column = fieldKey.slice(idx + 1);
      var entry = out.semantic.tables[tableId] || {};
      if (!entry.columns) { entry.columns = {}; }
      entry.columns[column] = {
        description: flat.columns[fieldKey].description,
        source: flat.columns[fieldKey].source || "human"
      };
      out.semantic.tables[tableId] = entry;
    });
    Object.keys(flat.transforms).sort().forEach(function (key) {
      var t = flat.transforms[key];
      out.semantic.transforms.push({
        from: t.from, to: t.to, description: t.description, source: t.source || "human"
      });
    });
    Object.keys(flat.synonyms).sort().forEach(function (key) {
      var g = flat.synonyms[key];
      out.semantic.synonyms.push({ fields: g.fields.slice(), reason: g.reason || "" });
    });
    Object.keys(flat.canonical).sort().forEach(function (field) {
      var d = flat.canonical[field];
      out.canonical.canonical_fields.push({
        field: d.field, aliases: (d.aliases || []).slice(), reason: d.reason || ""
      });
    });
    Object.keys(flat.relationships).sort().forEach(function (name) {
      var r = flat.relationships[name];
      out.relationships.relationships.push({
        name: r.name, models: (r.models || []).slice(),
        join_type: r.join_type, condition: r.condition
      });
    });
    return out;
  }
  function semJson(value) {
    return JSON.stringify(value === undefined ? null : value);
  }
  function semDiffMaps(baseMap, workMap, bucket) {
    var keys = {};
    Object.keys(baseMap || {}).forEach(function (k) { keys[k] = true; });
    Object.keys(workMap || {}).forEach(function (k) { keys[k] = true; });
    var count = 0;
    Object.keys(keys).forEach(function (k) {
      if (semJson(baseMap[k]) !== semJson(workMap[k])) { count++; }
    });
    return count;
  }
  function semCountChanges() {
    var base = semFlatten(SEM_BASELINE);
    var work = semFlatten(SEM);
    return semDiffMaps(base.tables, work.tables) +
      semDiffMaps(base.columns, work.columns) +
      semDiffMaps(base.transforms, work.transforms) +
      semDiffMaps(base.synonyms, work.synonyms) +
      semDiffMaps(base.canonical, work.canonical) +
      semDiffMaps(base.relationships, work.relationships);
  }
  function semChangedSections() {
    var changed = {};
    changed["semantic.yaml"] =
      semSerializeSemantic(SEM) !== semSerializeSemantic(SEM_BASELINE);
    changed["canonical.yaml"] =
      semSerializeCanonical(SEM) !== semSerializeCanonical(SEM_BASELINE);
    changed["relationships.yaml"] =
      semSerializeRelationships(SEM) !== semSerializeRelationships(SEM_BASELINE);
    return changed;
  }
  function semChangedOverrideFiles() {
    var changed = semChangedSections();
    return Object.keys(changed).filter(function (name) { return changed[name]; });
  }
  function semMergeMaps(base, work, disk) {
    var result = {};
    Object.keys(disk || {}).forEach(function (k) { result[k] = semClone(disk[k]); });
    var keys = {};
    Object.keys(base || {}).forEach(function (k) { keys[k] = true; });
    Object.keys(work || {}).forEach(function (k) { keys[k] = true; });
    Object.keys(keys).forEach(function (k) {
      if (semJson(base[k]) !== semJson(work[k])) {
        if (Object.prototype.hasOwnProperty.call(work, k)) {
          result[k] = semClone(work[k]);
        } else {
          delete result[k];
        }
      }
    });
    return result;
  }
  function semMergeFileWithDisk(fileName, diskText) {
    var parsed = parseYaml(diskText);
    var diskRoot = semRequireMapping(parsed, fileName);
    var diskState = semEmptyState();
    if (fileName === "semantic.yaml") {
      semRequireMapping(diskRoot.tables, "semantic.yaml.tables");
      semRequireList(diskRoot.transforms, "semantic.yaml.transforms");
      semRequireList(diskRoot.synonyms, "semantic.yaml.synonyms");
      diskState = semNormalizeState({
        semantic: {
          tables: diskRoot.tables || {},
          transforms: diskRoot.transforms || [],
          synonyms: diskRoot.synonyms || []
        }
      });
    } else if (fileName === "canonical.yaml") {
      semRequireList(diskRoot.canonical_fields, "canonical.yaml.canonical_fields");
      diskState = semNormalizeState({
        canonical: { canonical_fields: diskRoot.canonical_fields || [] }
      });
    } else if (fileName === "relationships.yaml") {
      semRequireList(diskRoot.relationships, "relationships.yaml.relationships");
      diskState = semNormalizeState({
        relationships: { relationships: diskRoot.relationships || [] }
      });
    } else {
      throw new Error("unknown overlay file: " + fileName);
    }
    var baseFlat = semFlatten(SEM_BASELINE);
    var workFlat = semFlatten(SEM);
    var diskFlat = semFlatten(diskState);
    var mergedFlat = {
      tables: {}, columns: {}, transforms: {},
      synonyms: {}, canonical: {}, relationships: {}
    };
    var sections = fileName === "semantic.yaml"
      ? ["tables", "columns", "transforms", "synonyms"]
      : (fileName === "canonical.yaml" ? ["canonical"] : ["relationships"]);
    sections.forEach(function (section) {
      mergedFlat[section] = semMergeMaps(baseFlat[section], workFlat[section], diskFlat[section]);
    });
    var merged = semUnflatten(mergedFlat);
    if (fileName === "semantic.yaml") {
      return { name: fileName, content: semSerializeSemantic(merged) };
    }
    if (fileName === "canonical.yaml") {
      return { name: fileName, content: semSerializeCanonical(merged) };
    }
    return { name: fileName, content: semSerializeRelationships(merged) };
  }

  // ---------- semantic state mutations ----------
  function semFindTable(tableId) {
    for (var i = 0; i < DATA.tables.length; i++) {
      if (DATA.tables[i].table_id === tableId) { return DATA.tables[i]; }
    }
    return null;
  }
  function semEnsureTableEntry(tableId) {
    if (!SEM.semantic.tables[tableId]) { SEM.semantic.tables[tableId] = {}; }
    return SEM.semantic.tables[tableId];
  }
  function semSetTableDescription(tableId, text) {
    var value = String(text == null ? "" : text).trim();
    var entry = SEM.semantic.tables[tableId];
    if (!value) {
      if (entry) {
        delete entry.description;
        delete entry.source;
        if (!entry.columns || !Object.keys(entry.columns).length) {
          delete SEM.semantic.tables[tableId];
        }
      }
      return;
    }
    entry = semEnsureTableEntry(tableId);
    entry.description = value;
    entry.source = "human";
  }
  function semSetColumnDescription(tableId, column, text) {
    var value = String(text == null ? "" : text).trim();
    var entry = SEM.semantic.tables[tableId];
    if (!value) {
      if (entry && entry.columns) {
        delete entry.columns[column];
        if (!Object.keys(entry.columns).length) { delete entry.columns; }
        if (entry.description === undefined && !entry.columns) {
          delete SEM.semantic.tables[tableId];
        }
      }
      return;
    }
    entry = semEnsureTableEntry(tableId);
    if (!entry.columns) { entry.columns = {}; }
    entry.columns[column] = { description: value, source: "human" };
  }
  function semSaveCanonical(fieldRaw, aliasesRaw, reasonRaw, originalField) {
    var field = semNormFieldRef(fieldRaw);
    var original = originalField ? semNormFieldRef(originalField) : null;
    var aliases = String(aliasesRaw || "").split(/[\n,]+/).map(function (s) {
      return s.trim();
    }).filter(Boolean).map(semNormFieldRef);
    var reason = String(reasonRaw == null ? "" : reasonRaw).trim();
    var list = SEM.canonical.canonical_fields.filter(function (d) {
      return d.field !== field && d.field !== original;
    });
    list.push({ field: field, aliases: aliases, reason: reason });
    SEM.canonical.canonical_fields = list;
  }
  function semDeleteCanonical(field) {
    SEM.canonical.canonical_fields = SEM.canonical.canonical_fields.filter(function (d) {
      return d.field !== field;
    });
  }
  function semSaveTransform(fromRaw, toRaw, descriptionRaw, originalFrom, originalTo) {
    var from = semNormFieldRef(fromRaw);
    var to = semNormFieldRef(toRaw);
    var origFrom = originalFrom ? semNormFieldRef(originalFrom) : null;
    var origTo = originalTo ? semNormFieldRef(originalTo) : null;
    var description = String(descriptionRaw == null ? "" : descriptionRaw).trim();
    var list = SEM.semantic.transforms.filter(function (t) {
      if (origFrom && origTo && t.from === origFrom && t.to === origTo) { return false; }
      return !(t.from === from && t.to === to);
    });
    if (description) {
      list.push({ from: from, to: to, description: description, source: "human" });
    }
    SEM.semantic.transforms = list;
  }
  function semDeleteTransform(from, to) {
    SEM.semantic.transforms = SEM.semantic.transforms.filter(function (t) {
      return !(t.from === from && t.to === to);
    });
  }
  function semSaveSynonym(fieldsRaw, reasonRaw, originalKey) {
    var fields = String(fieldsRaw || "").split(/[\n,]+/).map(function (s) {
      return s.trim();
    }).filter(Boolean).map(semNormFieldRef);
    if (!fields.length) { throw new Error("同义词组至少需要一个字段"); }
    var key = fields.slice().sort().join("|");
    var reason = String(reasonRaw == null ? "" : reasonRaw).trim();
    SEM.semantic.synonyms = SEM.semantic.synonyms.filter(function (g) {
      return g.fields.slice().sort().join("|") !== key &&
        (!originalKey || g.fields.slice().sort().join("|") !== originalKey);
    });
    SEM.semantic.synonyms.push({ fields: fields, reason: reason });
  }
  function semDeleteSynonym(key) {
    SEM.semantic.synonyms = SEM.semantic.synonyms.filter(function (g) {
      return g.fields.slice().sort().join("|") !== key;
    });
  }
  function semSaveRelationship(nameRaw, modelsRaw, joinTypeRaw, conditionRaw, originalName) {
    var name = String(nameRaw == null ? "" : nameRaw).trim();
    var condition = String(conditionRaw == null ? "" : conditionRaw).trim();
    var joinType = String(joinTypeRaw == null ? "" : joinTypeRaw).trim();
    var models = String(modelsRaw || "").split(/[\n,]+/).map(function (s) {
      return s.trim();
    }).filter(Boolean);
    if (!name) { throw new Error("关系名称不能为空"); }
    if (models.length !== 2) { throw new Error("models 需要恰好两个模型名"); }
    if (!joinType) { throw new Error("join_type 不能为空"); }
    if (!condition) { throw new Error("condition 不能为空"); }
    SEM.relationships.relationships = SEM.relationships.relationships.filter(function (r) {
      return r.name !== name && (!originalName || r.name !== originalName);
    });
    SEM.relationships.relationships.push({
      name: name, models: models, join_type: joinType, condition: condition
    });
  }
  function semDeleteRelationship(name) {
    SEM.relationships.relationships = SEM.relationships.relationships.filter(function (r) {
      return r.name !== name;
    });
  }
  function semSaveDraft() {
    try {
      if (semCountChanges() > 0) {
        window.localStorage.setItem(SEM_DRAFT_KEY, JSON.stringify({
          overlayHash: (DATA && DATA.overlay_hash) || "",
          state: SEM,
          updatedAt: Date.now()
        }));
      } else {
        window.localStorage.removeItem(SEM_DRAFT_KEY);
      }
    } catch (err) { /* storage unavailable */ }
  }
  function semAfterChange(message) {
    semSaveDraft();
    SEM_MESSAGE = message || "";
    renderDetail();
    syncSemanticChrome();
  }

  // ---------- semantic-aware detail rendering ----------
  function semSourceTag(source) {
    if (!source) { return ""; }
    return " <span class='src-tag'>" + esc(source) + "</span>";
  }
  function semTableDescription(t) {
    var entry = SEM.semantic.tables[t.table_id];
    if (entry && entry.description !== undefined) {
      return { text: entry.description, source: entry.source || "human", overlay: true };
    }
    var base = SEM_BASELINE.semantic.tables[t.table_id];
    if (base && base.description !== undefined) {
      return {
        text: "（已删除 overlay 表描述，重建后回退 metadata）",
        source: "待重建", overlay: false, pending: true
      };
    }
    return { text: t.description || "", source: t.description_source || "", overlay: false };
  }
  function semColumnDescriptionRow(row) {
    var tableId = row.table_id;
    var entry = SEM.semantic.tables[tableId];
    var overlay = entry && entry.columns && entry.columns[row.column_name];
    if (overlay) {
      return { text: overlay.description || "", source: overlay.source || "human", overlay: true };
    }
    var baseTable = SEM_BASELINE.semantic.tables[tableId];
    if (baseTable && baseTable.columns && baseTable.columns[row.column_name]) {
      return {
        text: "（已删除 overlay 字段描述，重建后回退 metadata）",
        source: "待重建", overlay: false, pending: true
      };
    }
    return {
      text: row.description || "",
      source: row.description_source || "",
      overlay: false
    };
  }
  function semDescForm(kind, title, value, saveAction, extraAttrs) {
    var formId = "sem-edit-form";
    return "<div class='sem-edit-form' id='" + formId + "' data-form='" + esc(kind) + "' " +
      (extraAttrs || "") + ">" +
      "<div class='sem-form-title'>" + esc(title) + "</div>" +
      "<textarea id='sem-input-desc' rows='3' placeholder='输入语义描述，留空保存即删除 overlay 条目'>" +
      esc(value || "") + "</textarea>" +
      "<div class='sem-form-actions'>" +
      "<button type='button' class='sem-btn sem-btn-primary' data-sem-action='" +
      esc(saveAction) + "' " + (extraAttrs || "") + ">保存</button>" +
      "<button type='button' class='sem-btn' data-sem-action='sem-cancel'>取消</button>" +
      "</div></div>";
  }
  function semTableDescriptionBlock(t) {
    var info = semTableDescription(t);
    var h = "<div class='sem-row'><span class='sem-label'>描述</span> " +
      (info.text ? esc(info.text) : "无") + semSourceTag(info.source) +
      " <button type='button' class='sem-btn' data-sem-action='sem-edit-table-desc' data-table='" +
      esc(t.table_id) + "'>编辑</button></div>";
    if (SEM_EDIT && SEM_EDIT.kind === "table-desc" && SEM_EDIT.tableId === t.table_id) {
      h += semDescForm("table-desc", "编辑表描述", info.pending ? "" : info.text, "sem-save-table-desc",
        "data-table='" + esc(t.table_id) + "'");
    }
    return h;
  }
  function semColumnDescriptionCell(t, col) {
    var info = semColumnDescriptionRow(col);
    var h = (info.text ? esc(info.text) : "") + semSourceTag(info.source) +
      " <button type='button' class='sem-btn' data-sem-action='sem-edit-col-desc' data-table='" +
      esc(t.table_id) + "' data-col='" + esc(col.column_name) + "'>编辑</button>";
    if (SEM_EDIT && SEM_EDIT.kind === "col-desc" &&
        SEM_EDIT.tableId === t.table_id && SEM_EDIT.column === col.column_name) {
      h += semDescForm("col-desc", "编辑字段描述", info.pending ? "" : info.text, "sem-save-col-desc",
        "data-table='" + esc(t.table_id) + "' data-col='" + esc(col.column_name) + "'");
    }
    return h;
  }
  function semTableRelationshipsBlock(t) {
    var model = t.model_name || "";
    var rels = SEM.relationships.relationships.filter(function (r) {
      return model && r.models.indexOf(model) >= 0;
    });
    var h = "<div class='sem-section'><h4>Join 关系（overlay）</h4>";
    if (!rels.length) { h += "<p class='sem-empty'>暂无手写 join 关系。</p>"; }
    rels.forEach(function (r) {
      h += "<div class='sem-row'><b>" + esc(r.name) + "</b> " +
        esc(r.models.join(" ↔ ")) + " [" + esc(r.join_type) + "]<br/>" +
        "<code>" + esc(r.condition) + "</code> " +
        "<button type='button' class='sem-btn' data-sem-action='sem-edit-rel' data-rel='" +
        esc(r.name) + "'>编辑</button> " +
        "<button type='button' class='sem-btn' data-sem-action='sem-delete-rel' data-rel='" +
        esc(r.name) + "'>删除</button>" +
        (SEM_EDIT && SEM_EDIT.kind === "rel" && SEM_EDIT.name === r.name ?
          semRelationshipForm(r, model) : "") + "</div>";
    });
    h += "<button type='button' class='sem-btn' data-sem-action='sem-new-rel' data-table='" +
      esc(t.table_id) + "'>新增 Join 关系</button>";
    if (SEM_EDIT && SEM_EDIT.kind === "rel" && SEM_EDIT.isNew) {
      h += semRelationshipForm({
        name: "", models: [model, ""], join_type: "MANY_TO_ONE", condition: ""
      }, model);
    }
    h += "</div>";
    return h;
  }
  var SEM_MODEL_INDEX = null;
  function semModelIndex() {
    if (SEM_MODEL_INDEX) { return SEM_MODEL_INDEX; }
    var colsByTable = {};
    DATA.columns.forEach(function (c) {
      if (!c.data_type) { return; }
      if (!colsByTable[c.table_id]) { colsByTable[c.table_id] = []; }
      colsByTable[c.table_id].push(c);
    });
    Object.keys(colsByTable).forEach(function (tid) {
      colsByTable[tid].sort(function (a, b) {
        var diff = (a.ordinal || 0) - (b.ordinal || 0);
        if (diff !== 0) { return diff; }
        return String(a.column_name) < String(b.column_name) ? -1 : 1;
      });
    });
    var modelToTable = {}, tableToModel = {};
    DATA.tables.forEach(function (t) {
      if (!t.model_name || !t.table_id) { return; }
      if (!colsByTable[t.table_id] || !colsByTable[t.table_id].length) { return; }
      modelToTable[t.model_name] = t.table_id;
      tableToModel[t.table_id] = t.model_name;
    });
    SEM_MODEL_INDEX = {
      colsByTable: colsByTable,
      modelToTable: modelToTable,
      tableToModel: tableToModel,
      models: Object.keys(modelToTable).sort()
    };
    return SEM_MODEL_INDEX;
  }
  function semIsValidModel(name) {
    return !!name && Object.prototype.hasOwnProperty.call(
      semModelIndex().modelToTable, name
    );
  }
  function semFieldsForModel(name) {
    var idx = semModelIndex();
    var tableId = idx.modelToTable[name];
    return tableId ? (idx.colsByTable[tableId] || []) : [];
  }
  function semFieldOptionsHtml(modelName, selectedValue, placeholder) {
    var fields = semFieldsForModel(modelName);
    var parts = ["<option value=''>" + esc(placeholder || "请选择字段") + "</option>"];
    fields.forEach(function (c) {
      var info = semColumnDescriptionRow(c);
      var label = c.column_name + " (" + (c.data_type || "?") + ")" +
        (info.text ? " — " + info.text : "");
      parts.push("<option value='" + esc(c.column_name) + "'" +
        (c.column_name === selectedValue ? " selected" : "") +
        " title='" + esc(label) + "'>" + esc(label) + "</option>");
    });
    return parts.join("");
  }
  function semSearchModels(query, currentModel, limit) {
    var q = String(query == null ? "" : query).trim().toLowerCase();
    var maxItems = limit || 200;
    var scored = [];
    semModelIndex().models.forEach(function (name) {
      if (name === currentModel) { return; }
      var lower = name.toLowerCase();
      var index = lower.indexOf(q);
      if (q && index < 0) { return; }
      var score = !q ? 2 : (lower === q ? 0 : (index === 0 ? 1 : 2));
      scored.push({ name: name, score: score });
    });
    scored.sort(function (a, b) {
      if (a.score !== b.score) { return a.score - b.score; }
      return a.name < b.name ? -1 : (a.name > b.name ? 1 : 0);
    });
    return {
      total: scored.length,
      matches: scored.slice(0, maxItems).map(function (entry) { return entry.name; })
    };
  }
  function semShowModelOptions(inputEl, form) {
    var list = document.getElementById("sem-join-target-model-list");
    if (!list) { return; }
    var currentModel = form ? (form.getAttribute("data-current-model") || "") : "";
    if (!currentModel && state.selected && state.selected.kind === "table") {
      currentModel = state.selected.ref.model_name || "";
    }
    var result = semSearchModels(inputEl ? inputEl.value : "", currentModel, 200);
    var html = result.matches.map(function (name) {
      return "<div class='sem-combo-item' data-model-option='" + esc(name) + "'>" +
        esc(name) + "</div>";
    }).join("");
    if (!result.matches.length) {
      html = "<div class='sem-combo-empty'>无匹配模型</div>";
    } else if (result.total > result.matches.length) {
      html += "<div class='sem-combo-empty'>还有 " +
        (result.total - result.matches.length) + " 个匹配，继续输入筛选</div>";
    }
    list.innerHTML = html;
    list.classList.add("open");
  }
  function semHideModelOptions() {
    var list = document.getElementById("sem-join-target-model-list");
    if (list) { list.classList.remove("open"); }
  }
  function semApplyTargetModelValue(targetModel, form) {
    var currentModel = form ? (form.getAttribute("data-current-model") || "") : "";
    if (!currentModel && state.selected && state.selected.kind === "table") {
      currentModel = state.selected.ref.model_name || "";
    }
    var select = document.getElementById("sem-join-target-field");
    if (!select) { return; }
    if (semIsValidModel(targetModel) && targetModel !== currentModel) {
      select.innerHTML = semFieldOptionsHtml(targetModel, "", "请选择目标字段");
      var modelsEl = document.getElementById("sem-rel-models");
      if (modelsEl) { modelsEl.value = currentModel + "\n" + targetModel; }
    } else {
      select.innerHTML = "<option value=''>请先选择目标模型</option>";
    }
  }
  function semJoinConditionLine(currentModel, currentField, targetModel, targetField) {
    return currentModel + "." + currentField + "=" + targetModel + "." + targetField;
  }
  function semParseModelNames(raw) {
    var seen = {};
    var names = [];
    String(raw == null ? "" : raw).split(/[\n,]+/).forEach(function (part) {
      var name = part.trim();
      if (!name || seen[name]) { return; }
      seen[name] = true;
      names.push(name);
    });
    return names;
  }
  function semOrderModelsForCurrent(modelsRaw, currentModel) {
    var names = semParseModelNames(modelsRaw);
    if (!currentModel) { return names; }
    var ordered = [currentModel];
    names.forEach(function (name) {
      if (name !== currentModel) { ordered.push(name); }
    });
    return ordered;
  }
  function semNormalizeJoinConditionLine(line) {
    var text = String(line == null ? "" : line).trim();
    text = text.replace(/^\s*and\s+/i, "").trim();
    return text.replace(/\s+/g, " ").toLowerCase();
  }
  function semAppendJoinCondition(conditionText, newLine) {
    var existing = String(conditionText == null ? "" : conditionText);
    var normNew = semNormalizeJoinConditionLine(newLine);
    if (normNew) {
      var lines = existing.split(/\r?\n/);
      for (var i = 0; i < lines.length; i++) {
        if (semNormalizeJoinConditionLine(lines[i]) === normNew) {
          return { duplicate: true, text: existing };
        }
      }
    }
    var trimmed = existing.replace(/\s+$/, "");
    return {
      duplicate: false,
      text: trimmed ? trimmed + "\nAND " + newLine : newLine
    };
  }
  function semAddJoinCondition(form) {
    var currentModel = form ? (form.getAttribute("data-current-model") || "") : "";
    if (!semIsValidModel(currentModel)) {
      throw new Error("当前表未生成有效 MDL 模型");
    }
    var currentFieldEl = document.getElementById("sem-join-current-field");
    var targetModelEl = document.getElementById("sem-join-target-model");
    var targetFieldEl = document.getElementById("sem-join-target-field");
    var conditionEl = document.getElementById("sem-rel-condition");
    var modelsEl = document.getElementById("sem-rel-models");
    var currentField = currentFieldEl ? String(currentFieldEl.value || "") : "";
    var targetModel = targetModelEl ? String(targetModelEl.value || "").trim() : "";
    var targetField = targetFieldEl ? String(targetFieldEl.value || "") : "";
    if (!currentField) { throw new Error("请选择当前模型字段"); }
    if (!targetModel) { throw new Error("请选择目标模型"); }
    if (targetModel === currentModel || !semIsValidModel(targetModel)) {
      throw new Error("目标模型必须是有效的其他 MDL 模型");
    }
    if (!targetField) { throw new Error("请选择目标模型字段"); }
    var validTargetFields = semFieldsForModel(targetModel).map(function (c) {
      return c.column_name;
    });
    if (validTargetFields.indexOf(targetField) < 0) {
      throw new Error("目标字段不属于所选目标模型");
    }
    var line = semJoinConditionLine(currentModel, currentField, targetModel, targetField);
    var result = semAppendJoinCondition(conditionEl ? conditionEl.value : "", line);
    if (result.duplicate) {
      SEM_MESSAGE = "条件已存在，未重复添加";
      syncSemanticChrome();
      return;
    }
    if (conditionEl) { conditionEl.value = result.text; }
    if (modelsEl) { modelsEl.value = currentModel + "\n" + targetModel; }
    SEM_MESSAGE = "已添加 join 条件（尚未保存）";
    syncSemanticChrome();
  }
  function semHandleDetailChange(evt) {
    var target = evt && evt.target;
    if (!target || target.id !== "sem-join-target-model") { return; }
    var form = target.closest ? target.closest(".sem-edit-form") : null;
    var targetModel = String(target.value || "").trim();
    semApplyTargetModelValue(targetModel, form);
    semShowModelOptions(target, form);
  }
  function semHandleDetailFocus(evt) {
    var target = evt && evt.target;
    if (!target || target.id !== "sem-join-target-model") { return; }
    var form = target.closest ? target.closest(".sem-edit-form") : null;
    semShowModelOptions(target, form);
  }
  function semRelationshipForm(rel, currentModel) {
    currentModel = currentModel || (
      state.selected && state.selected.kind === "table"
        ? (state.selected.ref.model_name || "") : ""
    );
    var options = ["MANY_TO_ONE", "ONE_TO_MANY", "ONE_TO_ONE", "MANY_TO_MANY"];
    var orderedModels = semOrderModelsForCurrent(rel.models || [], currentModel);
    var targetModel = orderedModels.length > 1 ? orderedModels[1] : "";
    var builder = "";
    if (semIsValidModel(currentModel)) {
      builder = "<div class='sem-join-builder'>" +
        "<div class='sem-form-title'>选择 Join 字段</div>" +
        "<label>当前字段<select id='sem-join-current-field'>" +
        semFieldOptionsHtml(currentModel, "", "请选择当前字段") + "</select></label>" +
        "<label>目标模型<div class='sem-combo'>" +
        "<input id='sem-join-target-model' class='sem-combo-input' autocomplete='off'" +
        " placeholder='输入模型名筛选' value='" + esc(targetModel) + "'>" +
        "<div id='sem-join-target-model-list' class='sem-combo-list'></div></div></label>" +
        "<label>目标字段<select id='sem-join-target-field'>" +
        semFieldOptionsHtml(targetModel, "", targetModel ? "请选择目标字段" : "请先选择目标模型") +
        "</select></label>" +
        "<button type='button' class='sem-btn' data-sem-action='sem-add-join-condition'>添加条件</button>" +
        "</div>";
    } else {
      builder = "<p class='sem-empty'>当前表未生成 MDL 模型（无带类型字段），" +
        "无法使用字段选择器；可手动填写 models/condition。</p>";
    }
    return "<div class='sem-edit-form' id='sem-edit-form' data-form='rel'" +
      " data-current-model='" + esc(currentModel) + "'>" +
      "<div class='sem-form-title'>Join 关系</div>" +
      "<label>name<input id='sem-rel-name' value='" + esc(rel.name || "") + "'></label>" +
      "<label>models（每行或逗号分隔两个 Wren 模型名）<textarea id='sem-rel-models' rows='2'>" +
      esc(orderedModels.join("\n")) + "</textarea></label>" +
      "<label>join_type<select id='sem-rel-join-type'>" +
      options.map(function (opt) {
        return "<option value='" + opt + "'" + ((rel.join_type || "MANY_TO_ONE") === opt ? " selected" : "") +
          ">" + opt + "</option>";
      }).join("") + "</select></label>" +
      "<label>condition<textarea id='sem-rel-condition' rows='2'>" +
      esc(rel.condition || "") + "</textarea></label>" +
      builder +
      "<div class='sem-form-actions'>" +
      "<button type='button' class='sem-btn sem-btn-primary' data-sem-action='sem-save-rel'>保存</button>" +
      "<button type='button' class='sem-btn' data-sem-action='sem-cancel'>取消</button>" +
      "</div></div>";
  }
  function semFieldKey(tableId, column) {
    return tableId + "." + column;
  }
  function semFieldDescriptionBlock(c) {
    var info = semColumnDescriptionRow(c);
    var fieldKey = semFieldKey(c.table_id, c.column_name);
    var h = "<div class='sem-row'><span class='sem-label'>描述</span> " +
      (info.text ? esc(info.text) : "无") + semSourceTag(info.source) +
      " <button type='button' class='sem-btn' data-sem-action='sem-edit-field-desc' data-table='" +
      esc(c.table_id) + "' data-col='" + esc(c.column_name) + "'>编辑</button></div>";
    if (SEM_EDIT && SEM_EDIT.kind === "field-desc" && SEM_EDIT.fieldKey === fieldKey) {
      h += semDescForm("field-desc", "编辑字段描述", info.pending ? "" : info.text, "sem-save-field-desc",
        "data-table='" + esc(c.table_id) + "' data-col='" + esc(c.column_name) + "'");
    }
    return h;
  }
  function semCanonicalFor(fieldKey) {
    return SEM.canonical.canonical_fields.filter(function (d) {
      return d.field === fieldKey;
    });
  }
  function semIsCanonical(fieldKey) {
    if (semCanonicalFor(fieldKey).length) { return true; }
    return SEM.canonical.canonical_fields.some(function (d) {
      return (d.aliases || []).indexOf(fieldKey) >= 0;
    });
  }
  function semCanonicalBlock(c) {
    var fieldKey = semFieldKey(c.table_id, c.column_name);
    var decls = semCanonicalFor(fieldKey);
    var h = "<div class='sem-section'><h4>标准字段（canonical）</h4>";
    if (!decls.length) {
      h += "<div class='sem-row'>未声明此字段为标准字段" +
        " <button type='button' class='sem-btn' data-sem-action='sem-new-canonical' data-field='" +
        esc(fieldKey) + "'>声明为标准字段</button></div>";
    }
    decls.forEach(function (d) {
      h += "<div class='sem-row'><b>" + esc(d.field) + "</b>";
      if (d.aliases && d.aliases.length) {
        h += "<br/>aliases: " + esc(d.aliases.join("、"));
      }
      if (d.reason) { h += "<br/>reason: " + esc(d.reason); }
      h += " <button type='button' class='sem-btn' data-sem-action='sem-edit-canonical' data-field='" +
        esc(fieldKey) + "'>编辑</button>" +
        " <button type='button' class='sem-btn' data-sem-action='sem-delete-canonical' data-field='" +
        esc(fieldKey) + "'>删除</button>" +
        (SEM_EDIT && SEM_EDIT.kind === "canonical" && SEM_EDIT.fieldKey === fieldKey ?
          semCanonicalForm(d) : "") + "</div>";
    });
    if (SEM_EDIT && SEM_EDIT.kind === "canonical" && SEM_EDIT.isNew &&
        SEM_EDIT.fieldKey === fieldKey) {
      h += semCanonicalForm({ field: fieldKey, aliases: [], reason: "" });
    }
    h += "</div>";
    return h;
  }
  function semCanonicalForm(d) {
    return "<div class='sem-edit-form' id='sem-edit-form' data-form='canonical'>" +
      "<div class='sem-form-title'>标准字段声明</div>" +
      "<label>field<input id='sem-canon-field' value='" + esc(d.field || "") + "'></label>" +
      "<label>aliases（每行或逗号分隔字段标识）<textarea id='sem-canon-aliases' rows='2'>" +
      esc((d.aliases || []).join("\n")) + "</textarea></label>" +
      "<label>reason<input id='sem-canon-reason' value='" + esc(d.reason || "") + "'></label>" +
      "<div class='sem-form-actions'>" +
      "<button type='button' class='sem-btn sem-btn-primary' data-sem-action='sem-save-canonical'>保存</button>" +
      "<button type='button' class='sem-btn' data-sem-action='sem-cancel'>取消</button>" +
      "</div></div>";
  }
  function semFieldTransformsBlock(c) {
    var fieldKey = semFieldKey(c.table_id, c.column_name);
    var pairs = {};
    DATA.column_lineage.forEach(function (l) {
      var from = l.from_table_id + "." + l.from_column;
      var to = l.to_table_id + "." + l.to_column;
      if (from === fieldKey || to === fieldKey) {
        var key = from + "\u0000" + to;
        if (!pairs[key]) { pairs[key] = { from: from, to: to, expression: l.expression || "" }; }
      }
    });
    SEM.semantic.transforms.forEach(function (t) {
      if (t.from === fieldKey || t.to === fieldKey) {
        var key = t.from + "\u0000" + t.to;
        if (!pairs[key]) { pairs[key] = { from: t.from, to: t.to, expression: "" }; }
      }
    });
    var h = "<div class='sem-section'><h4>加工口径（transform）</h4>";
    var keys = Object.keys(pairs).sort();
    if (!keys.length) { h += "<p class='sem-empty'>暂无可编辑的字段加工边。</p>"; }
    keys.forEach(function (key) {
      var edge = pairs[key];
      var overlay = SEM.semantic.transforms.filter(function (t) {
        return t.from === edge.from && t.to === edge.to;
      })[0];
      h += "<div class='sem-row'><code>" + esc(edge.from) + " → " + esc(edge.to) + "</code>";
      if (edge.expression) { h += " <span class='sem-expr'>" + esc(edge.expression) + "</span>"; }
      h += "<br/>说明: " + (overlay ? esc(overlay.description) + semSourceTag(overlay.source) : "无") +
        " <button type='button' class='sem-btn' data-sem-action='sem-edit-transform' data-from='" +
        esc(edge.from) + "' data-to='" + esc(edge.to) + "'>编辑</button>" +
        (overlay ? " <button type='button' class='sem-btn' data-sem-action='sem-delete-transform' data-from='" +
          esc(edge.from) + "' data-to='" + esc(edge.to) + "'>删除</button>" : "");
      if (SEM_EDIT && SEM_EDIT.kind === "transform" &&
          SEM_EDIT.from === edge.from && SEM_EDIT.to === edge.to) {
        h += semTransformForm(edge, overlay ? overlay.description : "");
      }
      h += "</div>";
    });
    h += "<button type='button' class='sem-btn' data-sem-action='sem-new-transform' data-field='" +
      esc(fieldKey) + "'>新增加工口径</button>";
    if (SEM_EDIT && SEM_EDIT.kind === "transform" && SEM_EDIT.isNew) {
      h += semTransformForm({ from: fieldKey, to: "" }, "");
    }
    h += "</div>";
    return h;
  }
  function semTransformForm(edge, description) {
    return "<div class='sem-edit-form' id='sem-edit-form' data-form='transform'>" +
      "<div class='sem-form-title'>加工口径说明</div>" +
      "<label>from<input id='sem-trans-form' value='" + esc(edge.from || "") + "'></label>" +
      "<label>to<input id='sem-trans-to' value='" + esc(edge.to || "") + "'></label>" +
      "<label>description（留空保存即删除该条说明）<textarea id='sem-trans-desc' rows='2'>" +
      esc(description || "") + "</textarea></label>" +
      "<div class='sem-form-actions'>" +
      "<button type='button' class='sem-btn sem-btn-primary' data-sem-action='sem-save-transform'>保存</button>" +
      "<button type='button' class='sem-btn' data-sem-action='sem-cancel'>取消</button>" +
      "</div></div>";
  }
  function semFieldSynonymsBlock(c) {
    var fieldKey = semFieldKey(c.table_id, c.column_name);
    var groups = SEM.semantic.synonyms.filter(function (g) {
      return g.fields.indexOf(fieldKey) >= 0;
    });
    var h = "<div class='sem-section'><h4>同义词组（synonyms）</h4>";
    if (!groups.length) { h += "<p class='sem-empty'>当前字段未加入同义词组。</p>"; }
    groups.forEach(function (g) {
      var key = g.fields.slice().sort().join("|");
      h += "<div class='sem-row'>" + esc(g.fields.join("、")) +
        (g.reason ? "<br/>reason: " + esc(g.reason) : "") +
        " <button type='button' class='sem-btn' data-sem-action='sem-edit-synonym' data-key='" +
        esc(key) + "'>编辑</button>" +
        " <button type='button' class='sem-btn' data-sem-action='sem-delete-synonym' data-key='" +
        esc(key) + "'>删除</button>" +
        (SEM_EDIT && SEM_EDIT.kind === "synonym" && SEM_EDIT.key === key ? semSynonymForm(g) : "") +
        "</div>";
    });
    h += "<button type='button' class='sem-btn' data-sem-action='sem-new-synonym' data-field='" +
      esc(fieldKey) + "'>新增同义词组</button>";
    if (SEM_EDIT && SEM_EDIT.kind === "synonym" && SEM_EDIT.isNew) {
      h += semSynonymForm({ fields: [fieldKey], reason: "" });
    }
    h += "</div>";
    return h;
  }
  function semSynonymForm(group) {
    return "<div class='sem-edit-form' id='sem-edit-form' data-form='synonym'>" +
      "<div class='sem-form-title'>同义词组</div>" +
      "<label>fields（每行或逗号分隔完整字段标识）<textarea id='sem-syn-fields' rows='3'>" +
      esc((group.fields || []).join("\n")) + "</textarea></label>" +
      "<label>reason<input id='sem-syn-reason' value='" + esc(group.reason || "") + "'></label>" +
      "<div class='sem-form-actions'>" +
      "<button type='button' class='sem-btn sem-btn-primary' data-sem-action='sem-save-synonym'>保存</button>" +
      "<button type='button' class='sem-btn' data-sem-action='sem-cancel'>取消</button>" +
      "</div></div>";
  }
  function semInputValue(id) {
    var node = document.getElementById(id);
    return node ? String(node.value || "") : "";
  }
  function semHandleDetailClick(evt) {
    var target = evt.target;
    if (!target || !target.closest) { return; }
    var comboItem = target.closest(".sem-combo-item");
    if (comboItem && comboItem.getAttribute("data-model-option")) {
      var comboInput = document.getElementById("sem-join-target-model");
      var selectedModel = comboItem.getAttribute("data-model-option");
      if (comboInput) { comboInput.value = selectedModel; }
      semApplyTargetModelValue(selectedModel, comboItem.closest(".sem-edit-form"));
      semHideModelOptions();
      return;
    }
    var syncButton = target.closest(".sync-meta-btn");
    if (syncButton) {
      var syncTableId = syncButton.getAttribute("data-sync-table");
      var syncTable = (DATA.tables || []).filter(function (t) {
        return t.table_id === syncTableId;
      })[0];
      if (syncTable) { semShowSyncMetadataDialog(syncTable); }
      return;
    }
    var taskSyncButton = target.closest(".sync-task-btn");
    if (taskSyncButton) {
      var syncTaskId = taskSyncButton.getAttribute("data-sync-task");
      var syncTask = (DATA.tasks || []).filter(function (t) {
        return t.task_id === syncTaskId;
      })[0];
      if (syncTask) { semShowSyncTaskDialog(syncTask); }
      return;
    }
    var btn = target.closest("[data-sem-action]");
    if (!btn) { return; }
    var action = btn.getAttribute("data-sem-action");
    try {
      if (action === "sem-cancel") {
        SEM_EDIT = null;
        renderDetail();
        return;
      }
      if (action === "sem-edit-table-desc") {
        SEM_EDIT = { kind: "table-desc", tableId: btn.getAttribute("data-table") };
        renderDetail(); return;
      }
      if (action === "sem-save-table-desc") {
        semSetTableDescription(btn.getAttribute("data-table"), semInputValue("sem-input-desc"));
        SEM_EDIT = null; semAfterChange("已更新表描述"); return;
      }
      if (action === "sem-edit-col-desc" || action === "sem-edit-field-desc") {
        var tableId = btn.getAttribute("data-table");
        var col = btn.getAttribute("data-col");
        SEM_EDIT = {
          kind: action === "sem-edit-col-desc" ? "col-desc" : "field-desc",
          tableId: tableId, column: col, fieldKey: tableId + "." + col
        };
        renderDetail(); return;
      }
      if (action === "sem-save-col-desc" || action === "sem-save-field-desc") {
        semSetColumnDescription(btn.getAttribute("data-table"), btn.getAttribute("data-col"),
          semInputValue("sem-input-desc"));
        SEM_EDIT = null; semAfterChange("已更新字段描述"); return;
      }
      if (action === "sem-new-canonical") {
        SEM_EDIT = { kind: "canonical", isNew: true, fieldKey: btn.getAttribute("data-field") };
        renderDetail(); return;
      }
      if (action === "sem-edit-canonical") {
        SEM_EDIT = { kind: "canonical", fieldKey: btn.getAttribute("data-field") };
        renderDetail(); return;
      }
      if (action === "sem-save-canonical") {
        var original = SEM_EDIT && SEM_EDIT.fieldKey;
        semSaveCanonical(semInputValue("sem-canon-field"), semInputValue("sem-canon-aliases"),
          semInputValue("sem-canon-reason"), original);
        SEM_EDIT = null; semAfterChange("已保存标准字段声明"); return;
      }
      if (action === "sem-delete-canonical") {
        semDeleteCanonical(btn.getAttribute("data-field"));
        SEM_EDIT = null; semAfterChange("已删除标准字段声明"); return;
      }
      if (action === "sem-new-transform") {
        SEM_EDIT = { kind: "transform", isNew: true, from: btn.getAttribute("data-field"), to: "" };
        renderDetail(); return;
      }
      if (action === "sem-edit-transform") {
        SEM_EDIT = { kind: "transform", from: btn.getAttribute("data-from"), to: btn.getAttribute("data-to") };
        renderDetail(); return;
      }
      if (action === "sem-save-transform") {
        var origFrom = SEM_EDIT && SEM_EDIT.from;
        var origTo = SEM_EDIT && SEM_EDIT.to;
        semSaveTransform(semInputValue("sem-trans-form"), semInputValue("sem-trans-to"),
          semInputValue("sem-trans-desc"), origFrom, origTo);
        SEM_EDIT = null; semAfterChange("已保存加工口径说明"); return;
      }
      if (action === "sem-delete-transform") {
        semDeleteTransform(btn.getAttribute("data-from"), btn.getAttribute("data-to"));
        SEM_EDIT = null; semAfterChange("已删除加工口径说明"); return;
      }
      if (action === "sem-new-synonym") {
        SEM_EDIT = { kind: "synonym", isNew: true, key: null, fieldKey: btn.getAttribute("data-field") };
        renderDetail(); return;
      }
      if (action === "sem-edit-synonym") {
        SEM_EDIT = { kind: "synonym", key: btn.getAttribute("data-key") };
        renderDetail(); return;
      }
      if (action === "sem-save-synonym") {
        var originalKey = SEM_EDIT && SEM_EDIT.key;
        semSaveSynonym(semInputValue("sem-syn-fields"), semInputValue("sem-syn-reason"), originalKey);
        SEM_EDIT = null; semAfterChange("已保存同义词组"); return;
      }
      if (action === "sem-delete-synonym") {
        semDeleteSynonym(btn.getAttribute("data-key"));
        SEM_EDIT = null; semAfterChange("已删除同义词组"); return;
      }
      if (action === "sem-add-join-condition") {
        semAddJoinCondition(btn.closest ? btn.closest(".sem-edit-form") : null);
        return;
      }
      if (action === "sem-new-rel") {
        SEM_EDIT = { kind: "rel", isNew: true, name: null, tableId: btn.getAttribute("data-table") };
        renderDetail(); return;
      }
      if (action === "sem-edit-rel") {
        SEM_EDIT = { kind: "rel", name: btn.getAttribute("data-rel") };
        renderDetail(); return;
      }
      if (action === "sem-save-rel") {
        var origRel = SEM_EDIT && SEM_EDIT.name;
        var relForm = btn.closest ? btn.closest(".sem-edit-form") : null;
        var relCurrentModel = relForm
          ? (relForm.getAttribute("data-current-model") || "") : "";
        var relModelsRaw = semInputValue("sem-rel-models");
        if (relCurrentModel) {
          relModelsRaw = semOrderModelsForCurrent(
            relModelsRaw, relCurrentModel
          ).join("\n");
        }
        semSaveRelationship(semInputValue("sem-rel-name"), relModelsRaw,
          semInputValue("sem-rel-join-type"), semInputValue("sem-rel-condition"), origRel);
        SEM_EDIT = null; semAfterChange("已保存 join 关系"); return;
      }
      if (action === "sem-delete-rel") {
        semDeleteRelationship(btn.getAttribute("data-rel"));
        SEM_EDIT = null; semAfterChange("已删除 join 关系"); return;
      }
    } catch (err) {
      SEM_MESSAGE = "错误：" + err.message;
      syncSemanticChrome();
    }
  }

  // ---------- semantic toolbar / banner / dialog ----------
  function semChangedFileList(includeAll) {
    var changed = semChangedSections();
    return semAllFiles(SEM).filter(function (file) {
      return includeAll || changed[file.name];
    });
  }
  function semDownloadFile(name, content, mime) {
    var blob = new Blob([content], { type: mime || "text/yaml;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }
  function semCopyText(text, okMessage) {
    if (navigator && navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () {
        SEM_MESSAGE = okMessage || "已复制 YAML 到剪贴板";
        syncSemanticChrome();
      });
    }
    return Promise.reject(new Error("当前浏览器不支持剪贴板 API"));
  }
  function semShellQuote(value) {
    return "'" + String(value).replace(/'/g, "'\\''") + "'";
  }
  function semSyncCommand(table) {
    return "rockdata table sync-metadata " + semShellQuote(table.table_id);
  }
  function semSyncScript(table) {
    var cmd = semSyncCommand(table);
    var configPath = DATA && DATA.config_path ? String(DATA.config_path) : "";
    if (configPath) { cmd += " --config " + semShellQuote(configPath); }
    return "#!/usr/bin/env bash\nset -euo pipefail\nexec " + cmd + "\n";
  }
  function semSyncScriptName(table) {
    return "sync-metadata-" + String(table.table_id).replace(/[^A-Za-z0-9._-]/g, "_") + ".sh";
  }
  function semShowSyncMetadataDialog(table) {
    SEM_SYNC_TABLE = table;
    SEM_SYNC_TASK = null;
    var dialog = document.getElementById("semantic-dialog");
    dialog.innerHTML = "<div class='panel'><h3>同步元数据</h3>" +
      "<p class='sem-dialog-hint'>使用本机已配置的 aliyun CLI 从数据地图拉取当前表元数据。" +
      "复制或下载命令后在项目终端运行，完成后刷新本页查看结果。</p>" +
      "<pre class='sem-cmd'>" + esc(semSyncCommand(table)) + "</pre>" +
      "<div class='sem-form-actions'>" +
      "<button type='button' class='sem-btn sem-btn-primary' data-dialog-action='sync-copy'>复制命令</button>" +
      "<button type='button' class='sem-btn' data-dialog-action='sync-download'>下载 .sh</button>" +
      "<button type='button' class='sem-btn' data-dialog-action='close'>关闭</button>" +
      "</div></div>";
    dialog.classList.add("open");
  }
  function semTaskSyncCommand(task) {
    return "rockdata task sync " + semShellQuote(task.task_id);
  }
  function semTaskSyncScript(task) {
    var cmd = semTaskSyncCommand(task);
    var configPath = DATA && DATA.config_path ? String(DATA.config_path) : "";
    if (configPath) { cmd += " --config " + semShellQuote(configPath); }
    return "#!/usr/bin/env bash\nset -euo pipefail\nexec " + cmd + "\n";
  }
  function semTaskSyncScriptName(task) {
    return "sync-task-" + String(task.task_id).replace(/[^A-Za-z0-9._-]/g, "_") + ".sh";
  }
  function semShowSyncTaskDialog(task) {
    SEM_SYNC_TASK = task;
    SEM_SYNC_TABLE = null;
    var dialog = document.getElementById("semantic-dialog");
    dialog.innerHTML = "<div class='panel'><h3>同步任务</h3>" +
      "<p class='sem-dialog-hint'>使用本机已配置的 aliyun CLI 从 DataWorks 拉取当前任务完整定义，" +
      "并递推同步下游任务（可自行追加 --down N / --no-build 参数）。" +
      "复制或下载命令后在项目终端运行，完成后刷新本页查看结果。</p>" +
      "<pre class='sem-cmd'>" + esc(semTaskSyncCommand(task)) + "</pre>" +
      "<div class='sem-form-actions'>" +
      "<button type='button' class='sem-btn sem-btn-primary' data-dialog-action='task-sync-copy'>复制命令</button>" +
      "<button type='button' class='sem-btn' data-dialog-action='task-sync-download'>下载 .sh</button>" +
      "<button type='button' class='sem-btn' data-dialog-action='close'>关闭</button>" +
      "</div></div>";
    dialog.classList.add("open");
  }
  function semShowExportDialog() {
    var files = semChangedFileList(false);
    SEM_DIALOG_FILES = files;
    var dialog = document.getElementById("semantic-dialog");
    if (!files.length) {
      dialog.innerHTML = "<div class='panel'><h3>导出语义</h3><p>当前没有需要导出的语义变更。</p>" +
        "<button type='button' class='sem-btn' data-dialog-action='close'>关闭</button></div>";
      dialog.classList.add("open");
      return;
    }
    dialog.innerHTML = "<div class='panel'><h3>导出语义 overlay 文件</h3>" +
      "<p class='sem-dialog-hint'>下载后覆盖到 rockdata-out/mdl/overlay/ 目录，再运行 " +
      "<code>rockdata build</code> 生效。</p>" +
      files.map(function (file, index) {
        return "<div class='sem-dialog-row'><b>" + esc(file.name) + "</b>" +
          "<button type='button' class='sem-btn' data-dialog-action='download' data-index='" +
          index + "'>下载</button>" +
          "<button type='button' class='sem-btn' data-dialog-action='copy' data-index='" +
          index + "'>复制 YAML</button></div>";
      }).join("") +
      "<div class='sem-form-actions'><button type='button' class='sem-btn' data-dialog-action='download-all'>" +
      "全部下载</button><button type='button' class='sem-btn' data-dialog-action='close'>关闭</button></div></div>";
    dialog.classList.add("open");
  }
  function semDialogClick(evt) {
    var target = evt.target;
    if (!target || !target.closest) { return; }
    var button = target.closest("[data-dialog-action]");
    if (!button) { return; }
    var action = button.getAttribute("data-dialog-action");
    var dialog = document.getElementById("semantic-dialog");
    try {
      if (action === "close") {
        dialog.classList.remove("open");
        return;
      }
      if (action === "sync-copy") {
        if (!SEM_SYNC_TABLE) { return; }
        semCopyText(semSyncCommand(SEM_SYNC_TABLE), "已复制同步命令到剪贴板").catch(function (err) {
          SEM_MESSAGE = err.message;
          syncSemanticChrome();
        });
        return;
      }
      if (action === "sync-download") {
        if (!SEM_SYNC_TABLE) { return; }
        semDownloadFile(
          semSyncScriptName(SEM_SYNC_TABLE),
          semSyncScript(SEM_SYNC_TABLE),
          "text/x-shellscript;charset=utf-8"
        );
        return;
      }
      if (action === "task-sync-copy") {
        if (!SEM_SYNC_TASK) { return; }
        semCopyText(semTaskSyncCommand(SEM_SYNC_TASK), "已复制同步任务命令到剪贴板").catch(function (err) {
          SEM_MESSAGE = err.message;
          syncSemanticChrome();
        });
        return;
      }
      if (action === "task-sync-download") {
        if (!SEM_SYNC_TASK) { return; }
        semDownloadFile(
          semTaskSyncScriptName(SEM_SYNC_TASK),
          semTaskSyncScript(SEM_SYNC_TASK),
          "text/x-shellscript;charset=utf-8"
        );
        return;
      }
      if (action === "download") {
        var i = parseInt(button.getAttribute("data-index"), 10);
        var file = SEM_DIALOG_FILES[i];
        if (file) { semDownloadFile(file.name, file.content); }
        return;
      }
      if (action === "copy") {
        var ci = parseInt(button.getAttribute("data-index"), 10);
        var cf = SEM_DIALOG_FILES[ci];
        if (cf) { semCopyText(cf.content).catch(function (err) { SEM_MESSAGE = err.message; syncSemanticChrome(); }); }
        return;
      }
      if (action === "download-all") {
        SEM_DIALOG_FILES.forEach(function (f) { semDownloadFile(f.name, f.content); });
        return;
      }
    } catch (err) {
      SEM_MESSAGE = "错误：" + err.message;
      syncSemanticChrome();
    }
  }
  async function semWriteOverlayDirectory() {
    if (!window.showDirectoryPicker) {
      throw new Error("当前浏览器不支持 File System Access API（请使用 Chromium 浏览器或改用导出模式）");
    }
    var changed = semChangedOverrideFiles();
    if (!changed.length) {
      SEM_MESSAGE = "当前没有需要写入 overlay 的变更";
      syncSemanticChrome();
      return;
    }
    var dir = await window.showDirectoryPicker({ mode: "readwrite" });
    var plans = [];
    for (var i = 0; i < changed.length; i++) {
      var name = changed[i];
      var handle = null;
      var originalText = null;
      try {
        handle = await dir.getFileHandle(name);
        var file = await handle.getFile();
        originalText = await file.text();
      } catch (err) {
        if (err && err.name === "NotFoundError") {
          handle = null;
          originalText = null;
        } else {
          throw err;
        }
      }
      var content;
      if (handle && originalText !== null) {
        var merged = semMergeFileWithDisk(name, originalText);
        content = merged.content;
      } else {
        content = semAllFiles(SEM).filter(function (f) { return f.name === name; })[0].content;
      }
      plans.push({ name: name, handle: handle, originalText: originalText, content: content });
    }
    // Parse/merge all files successfully before touching disk.
    for (var j = 0; j < plans.length; j++) {
      var plan2 = plans[j];
      if (plan2.handle && plan2.originalText !== null) {
        var bakHandle = await dir.getFileHandle(plan2.name + ".bak", { create: true });
        var bakWritable = await bakHandle.createWritable();
        await bakWritable.write(plan2.originalText);
        await bakWritable.close();
      }
      var targetHandle = plan2.handle || await dir.getFileHandle(plan2.name, { create: true });
      var writable = await targetHandle.createWritable();
      await writable.write(plan2.content);
      await writable.close();
    }
    // The write succeeded; align in-page baseline with the merged overlay.
    var mergedOverall = semClone(SEM_BASELINE);
    plans.forEach(function (planItem) {
      var parsedContent = parseYaml(planItem.content);
      if (planItem.name === "semantic.yaml") {
        mergedOverall.semantic = semNormalizeState({ semantic: parsedContent }).semantic;
      } else if (planItem.name === "canonical.yaml") {
        mergedOverall.canonical = semNormalizeState({ canonical: parsedContent }).canonical;
      } else if (planItem.name === "relationships.yaml") {
        mergedOverall.relationships = semNormalizeState({ relationships: parsedContent }).relationships;
      }
    });
    SEM_BASELINE = semClone(mergedOverall);
    SEM = semClone(mergedOverall);
    SEM_EDIT = null;
    try { window.localStorage.removeItem(SEM_DRAFT_KEY); } catch (err) { /* ignore */ }
    SEM_MESSAGE = "已写入 overlay：" + changed.join("、") + "；请运行 rockdata build 使快照和报告生效";
    if (state.selected) { renderDetail(); }
    syncSemanticChrome();
  }
  function syncSemanticChrome() {
    var status = document.getElementById("semantic-status");
    var exportBtn = document.getElementById("btn-export-semantic");
    var writeBtn = document.getElementById("btn-write-semantic");
    var banner = document.getElementById("semantic-banner");
    var count = semCountChanges();
    if (status) {
      status.textContent = count > 0 ? "语义变更 " + count + " 项（待重建）" : "";
    }
    if (exportBtn) { exportBtn.disabled = count === 0; }
    if (writeBtn) { writeBtn.disabled = count === 0; }
    if (!banner) { return; }
    var parts = [];
    if (SEM_PENDING_DRAFT) {
      parts.push("<b>检测到本地语义草稿与当前构建基线不一致</b>，是否保留？ " +
        "<button type='button' class='sem-btn' data-sem-banner='keep-draft'>保留草稿</button> " +
        "<button type='button' class='sem-btn' data-sem-banner='discard-draft'>丢弃草稿</button>");
    }
    if (SEM_MESSAGE) {
      parts.push("<span>" + esc(SEM_MESSAGE) + "</span> " +
        "<button type='button' class='sem-btn' data-sem-banner='dismiss'>知道了</button>");
    }
    banner.innerHTML = parts.join(" ");
    banner.classList.toggle("show", parts.length > 0);
  }
  function semBannerClick(evt) {
    var target = evt.target;
    if (!target || !target.getAttribute) { return; }
    var action = target.getAttribute("data-sem-banner");
    if (!action) { return; }
    if (action === "dismiss") {
      SEM_MESSAGE = "";
    } else if (action === "discard-draft") {
      SEM_PENDING_DRAFT = null;
      try { window.localStorage.removeItem(SEM_DRAFT_KEY); } catch (err) { /* ignore */ }
      SEM_MESSAGE = "已丢弃本地草稿";
    } else if (action === "keep-draft") {
      if (SEM_PENDING_DRAFT && SEM_PENDING_DRAFT.state) {
        SEM = semSafeNormalize(SEM_PENDING_DRAFT.state);
        SEM_MESSAGE = "已恢复本地草稿（与当前报告基线不同，请检查后重新导出/写入）";
        semSaveDraft();
      }
      SEM_PENDING_DRAFT = null;
    }
    syncSemanticChrome();
  }
  function semClearEdit() {
    SEM_EDIT = null;
  }
  function semInit() {
    SEM_BASELINE = semSafeNormalize(DATA && DATA.overlay);
    SEM = semClone(SEM_BASELINE);
    try {
      var stored = window.localStorage && window.localStorage.getItem(SEM_DRAFT_KEY);
      if (stored) {
        var draft = JSON.parse(stored);
        if (draft && draft.state) {
          var draftState = semSafeNormalize(draft.state);
          if (draft.overlayHash === ((DATA && DATA.overlay_hash) || "")) {
            SEM = draftState;
            SEM_MESSAGE = "已恢复本地语义草稿（待 rockdata build 生效）";
          } else {
            SEM_PENDING_DRAFT = { state: draftState, overlayHash: draft.overlayHash };
          }
        }
      }
    } catch (err) { /* localStorage unavailable or corrupt */ }
    var detail = document.getElementById("detail");
    if (detail) {
      detail.addEventListener("click", semHandleDetailClick);
      detail.addEventListener("input", semHandleDetailChange);
      detail.addEventListener("change", semHandleDetailChange);
      detail.addEventListener("focusin", semHandleDetailFocus);
    }
    document.addEventListener("mousedown", function (evt) {
      var target = evt && evt.target;
      if (!target || !target.closest || !target.closest(".sem-combo")) {
        semHideModelOptions();
      }
    });
    var banner = document.getElementById("semantic-banner");
    if (banner) { banner.addEventListener("click", semBannerClick); }
    var dialog = document.getElementById("semantic-dialog");
    if (dialog) { dialog.addEventListener("click", semDialogClick); }
    var exportBtn = document.getElementById("btn-export-semantic");
    if (exportBtn) { exportBtn.addEventListener("click", semShowExportDialog); }
    var writeBtn = document.getElementById("btn-write-semantic");
    if (writeBtn) {
      writeBtn.addEventListener("click", function () {
        SEM_MESSAGE = "请选择 rockdata-out/mdl/overlay 目录...";
        syncSemanticChrome();
        semWriteOverlayDirectory().catch(function (err) {
          SEM_MESSAGE = "写入失败，未修改文件：" + (err && err.message ? err.message : String(err));
          syncSemanticChrome();
        });
      });
    }
    syncSemanticChrome();
  }
  window.__rockdataSemantic = {
    getState: function () { return semClone(SEM); },
    getBaseline: function () { return semClone(SEM_BASELINE); },
    setTableDescription: semSetTableDescription,
    setColumnDescription: semSetColumnDescription,
    saveCanonical: semSaveCanonical,
    deleteCanonical: semDeleteCanonical,
    saveTransform: semSaveTransform,
    deleteTransform: semDeleteTransform,
    saveSynonym: semSaveSynonym,
    deleteSynonym: semDeleteSynonym,
    saveRelationship: semSaveRelationship,
    deleteRelationship: semDeleteRelationship,
    countChanges: semCountChanges,
    changedFiles: semChangedOverrideFiles,
    exportFiles: function () {
      var changed = semChangedSections();
      return semAllFiles(SEM).filter(function (f) { return changed[f.name]; });
    },
    serializeSemanticYaml: function () { return semSerializeSemantic(SEM); },
    serializeCanonicalYaml: function () { return semSerializeCanonical(SEM); },
    serializeRelationshipsYaml: function () { return semSerializeRelationships(SEM); },
    parseYaml: parseYaml,
    mergeFileWithDisk: semMergeFileWithDisk,
    normalizeFieldRef: semNormFieldRef,
    normalizeTableRef: semNormTableRef,
    normalizeState: semSafeNormalize,
    saveDraft: semSaveDraft,
    validModels: function () { return semModelIndex().models.slice(); },
    fieldsForModel: function (name) {
      return semFieldsForModel(name).map(function (c) { return c.column_name; });
    },
    joinConditionLine: semJoinConditionLine,
    normalizeJoinConditionLine: semNormalizeJoinConditionLine,
    appendJoinCondition: semAppendJoinCondition,
    addJoinCondition: semAddJoinCondition,
    searchModels: semSearchModels,
    showModelOptions: semShowModelOptions,
    hideModelOptions: semHideModelOptions,
    applyTargetModelValue: semApplyTargetModelValue,
    orderModelsForCurrent: semOrderModelsForCurrent,
    relationshipFormHtml: semRelationshipForm
  };
  semInit();
"""
