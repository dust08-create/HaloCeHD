// Export the current program for compact offline RE queries.
// @category Halo720
import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Instant;
import java.util.*;

import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.framework.Application;
import ghidra.program.model.address.*;
import ghidra.program.model.data.StringDataInstance;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import ghidra.program.util.DefinedDataIterator;

public class GhidraExport extends GhidraScript {
    private FunctionManager fm;
    private ReferenceManager rm;

    private static String addr(Address a) {
        if (a == null) return "";
        if (a.isMemoryAddress()) return String.format("0x%08x", a.getOffset());
        return a.toString(); // Preserve non-memory address spaces (external symbols).
    }

    private static String esc(String s) {
        return s == null ? "" : s.replace("\\", "\\\\").replace("\t", "\\t")
            .replace("\r", "\\r").replace("\n", "\\n");
    }

    private static String json(String s) {
        StringBuilder b = new StringBuilder("\"");
        for (char c : (s == null ? "" : s).toCharArray()) {
            if (c == '"' || c == '\\') b.append('\\').append(c);
            else if (c < 32) b.append(String.format("\\u%04x", (int)c));
            else b.append(c);
        }
        return b.append('"').toString();
    }

    private static BufferedWriter writer(Path path) throws IOException {
        return Files.newBufferedWriter(path, StandardCharsets.UTF_8);
    }

    private static void row(BufferedWriter out, Object... cells) throws IOException {
        for (int i = 0; i < cells.length; i++) {
            if (i > 0) out.write('\t');
            out.write(esc(String.valueOf(cells[i])));
        }
        out.newLine();
    }

    private Function function(Address a) {
        Function f = fm.getFunctionAt(a);
        return f != null ? f : fm.getFunctionContaining(a);
    }

    private String entry(Function f) {
        return f == null ? "" : addr(f.getEntryPoint());
    }

    private String source(Function f) {
        // SourceType alone cannot distinguish XbSymbolDatabase imports. Only mark
        // xbsymbol when the namespace or a function tag actually records it.
        String evidence = f.getParentNamespace().getName(true).toLowerCase(Locale.ROOT);
        for (FunctionTag tag : f.getTags()) evidence += " " + tag.getName().toLowerCase(Locale.ROOT);
        if (evidence.contains("xbsymbol")) return "xbsymbol";
        SourceType s = f.getSymbol().getSource();
        if (s == SourceType.USER_DEFINED) return "user";
        if (s == SourceType.IMPORTED) return "import";
        return "analysis";
    }

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length != 1) throw new IllegalArgumentException("GhidraExport.java OUTPUT_DIR");
        Path out = Paths.get(args[0]);
        Files.createDirectories(out.resolve("decomp"));
        // meta.json is the completion marker. A failed/cancelled run has no marker.
        Files.deleteIfExists(out.resolve("meta.json"));
        try (DirectoryStream<Path> old = Files.newDirectoryStream(out.resolve("decomp"), "*.c")) {
            for (Path p : old) Files.delete(p);
        }
        fm = currentProgram.getFunctionManager();
        rm = currentProgram.getReferenceManager();
        List<Function> functions = new ArrayList<>();
        for (Function f : fm.getFunctions(true)) functions.add(f);
        Map<String, Set<String>> callers = new HashMap<>(), callees = new HashMap<>();
        long xrefCount = 0;
        try (BufferedWriter xrefs = writer(out.resolve("xrefs.tsv"))) {
            row(xrefs, "from_func", "from_addr", "to_func", "to_addr", "type");
            AddressIterator sources = rm.getReferenceSourceIterator(currentProgram.getMemory(), true);
            while (sources.hasNext()) {
                monitor.checkCancelled();
                Address a = sources.next();
                // Multiple operands can encode the same exported edge.
                Set<String> seen = new HashSet<>();
                for (Reference ref : rm.getReferencesFrom(a)) {
                    RefType type = ref.getReferenceType();
                    if (!type.isCall() && !type.isData()) continue;
                    if (!ref.getToAddress().isMemoryAddress() && !ref.isExternalReference()) continue;
                    Function from = function(a), to = function(ref.getToAddress());
                    String fromEntry = entry(from), toEntry = entry(to);
                    String kind = type.isCall() ? "call" : "data";
                    if (!seen.add(addr(ref.getToAddress()) + ":" + kind)) continue;
                    row(xrefs, fromEntry, addr(a), toEntry, addr(ref.getToAddress()), kind);
                    xrefCount++;
                    if (type.isCall() && from != null && to != null) {
                        callees.computeIfAbsent(fromEntry, k -> new HashSet<>()).add(toEntry);
                        callers.computeIfAbsent(toEntry, k -> new HashSet<>()).add(fromEntry);
                    }
                }
            }
        }
        int failures = 0;
        DecompInterface decompiler = new DecompInterface();
        try (BufferedWriter table = writer(out.resolve("functions.tsv"))) {
            row(table, "entry", "name", "size", "calling_convention", "signature",
                "caller_count", "callee_count", "namespace", "source");
            if (!decompiler.openProgram(currentProgram)) {
                throw new IOException("Cannot open decompiler: " + decompiler.getLastMessage());
            }
            for (Function f : functions) {
                monitor.checkCancelled();
                String e = entry(f);
                row(table, e, f.getName(), f.getBody().getNumAddresses(),
                    f.getCallingConventionName(), f.getSignature().getPrototypeString(),
                    callers.getOrDefault(e, Collections.emptySet()).size(),
                    callees.getOrDefault(e, Collections.emptySet()).size(),
                    f.getParentNamespace().getName(true), source(f));
                String code;
                try {
                    DecompileResults r = decompiler.decompileFunction(f, 60, monitor);
                    if (!r.decompileCompleted() || r.getDecompiledFunction() == null) {
                        throw new IOException(r.getErrorMessage());
                    }
                    code = r.getDecompiledFunction().getC();
                }
                catch (Exception ex) {
                    monitor.checkCancelled();
                    failures++;
                    code = "/* Decompilation failed: " + String.valueOf(ex.getMessage()).replace("*/", "* /") + " */\n";
                }
                Files.writeString(out.resolve("decomp").resolve(String.format("%08x.c", f.getEntryPoint().getOffset())), code, StandardCharsets.UTF_8);
            }
        }
        finally {
            decompiler.dispose();
        }
        int stringCount = 0;
        try (BufferedWriter strings = writer(out.resolve("strings.tsv"))) {
            row(strings, "addr", "length", "text", "referencing_funcs");
            for (Data data : DefinedDataIterator.byDataInstance(currentProgram, StringDataInstance::isString)) {
                monitor.checkCancelled();
                StringDataInstance instance = StringDataInstance.getStringDataInstance(data);
                String text = instance.getStringValue();
                if (text == null) continue;
                Set<String> refs = new TreeSet<>();
                AddressIterator destinations = rm.getReferenceDestinationIterator(
                    new AddressSet(data.getMinAddress(), data.getMaxAddress()), true);
                while (destinations.hasNext()) {
                    monitor.checkCancelled();
                    for (Reference r : rm.getReferencesTo(destinations.next())) {
                        Function f = function(r.getFromAddress());
                        if (f != null) refs.add(entry(f));
                    }
                }
                row(strings, addr(data.getAddress()), data.getLength(), text, String.join(",", refs));
                stringCount++;
            }
        }
        String meta = "{\n  \"functions\": " + functions.size() + ",\n  \"xrefs\": " + xrefCount +
            ",\n  \"strings\": " + stringCount + ",\n  \"decomp_failures\": " + failures +
            ",\n  \"ghidra_version\": " + json(Application.getApplicationVersion()) +
            ",\n  \"program\": " + json(currentProgram.getName()) +
            ",\n  \"program_hash\": " + json(currentProgram.getExecutableSHA256()) +
            ",\n  \"hash_algorithm\": \"sha256\",\n  \"export_time\": " + json(Instant.now().toString()) + "\n}\n";
        Files.writeString(out.resolve("meta.json"), meta, StandardCharsets.UTF_8);
        println("Exported " + functions.size() + " functions, " + xrefCount + " xrefs, " + stringCount +
            " strings; " + failures + " decompiler failures -> " + out);
    }
}
