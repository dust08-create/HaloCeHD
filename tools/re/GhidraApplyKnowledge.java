// Apply RE_TYPE declarations and reviewed absolute 32-bit jump tables.
// @category Halo720
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.regex.*;

import ghidra.app.cmd.function.CreateFunctionCmd;
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.app.script.GhidraScript;
import ghidra.app.util.cparser.C.CParser;
import ghidra.program.database.function.OverlappingFunctionException;
import ghidra.program.model.address.*;
import ghidra.program.model.data.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.pcode.HighFunction;
import ghidra.program.model.pcode.JumpTable;
import ghidra.program.model.symbol.*;

public class GhidraApplyKnowledge extends GhidraScript {
    private int accepted = 0, conflicts = 0, skipped = 0, alreadyApplied = 0, reported = 0;
    // Only known analysis limitations are nonfatal. Parsing, memory, symbol and
    // unexpected API failures still use CONFLICT and block the export stage.
    private static class RowProblem extends Exception {
        RowProblem(String message) { super(message); }
    }
    private static final Pattern TYPE = Pattern.compile("^// RE_TYPE (\\w+)\\t([^\\t\\n]+)\\t([^\\n]+)\\n", Pattern.MULTILINE);

    private String decode(String value) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < value.length(); i++) {
            char ch = value.charAt(i);
            if (ch == '\\' && i + 1 < value.length()) {
                char next = value.charAt(i + 1);
                if (next == '\\' || next == 't' || next == 'r' || next == 'n') {
                    ch = next == 't' ? '\t' : next == 'r' ? '\r' : next == 'n' ? '\n' : '\\';
                    i++;
                }
            }
            out.append(ch);
        }
        return out.toString();
    }

    private void trust(String value, String evidence) {
        if (!Set.of("hw-verified", "reviewed", "provisional").contains(value) || evidence.isBlank())
            throw new IllegalArgumentException("invalid trust or empty evidence");
    }

    private Address address(String text) {
        String raw = text.trim().replaceFirst("(?i)^0x", "");
        if (!raw.matches("[0-9a-fA-F]{1,8}")) throw new IllegalArgumentException("invalid Xbox VA " + text);
        Address result = currentProgram.getAddressFactory().getDefaultAddressSpace().getAddress(Long.parseLong(raw, 16));
        if (!currentProgram.getMemory().contains(result)) throw new IllegalArgumentException("unmapped VA " + text);
        return result;
    }

    private void conflict(String row, Exception ex) throws Exception {
        monitor.checkCancelled();
        conflicts++;
        printerr("CONFLICT " + row + ": " + ex.getMessage());
    }

    private DataType parseType(String declaration, String name, DataTypeManager scratch,
                               DataTypeManager programTypes) throws Exception {
        // Never parse into the live manager: CParser can reuse existing composites
        // before conflict checks. Definitions are built in an isolated manager;
        // program types supply only dependencies (previous RE_TYPE declarations).
        CParser parser = new CParser(scratch, true, new DataTypeManager[]{programTypes});
        DataType parsed = parser.parse(declaration);
        if (!parser.didParseSucceed() || parsed == null || !parsed.getName().equals(name))
            throw new IllegalArgumentException("type name mismatch or C parse failed: " + parser.getParseMessages());
        return parsed;
    }

    private void applyTypes(Path path) throws Exception {
        String text = Files.readString(path, StandardCharsets.UTF_8).replace("\r\n", "\n");
        List<String[]> rows = new ArrayList<>();
        List<Integer> starts = new ArrayList<>(), ends = new ArrayList<>();
        Matcher matcher = TYPE.matcher(text);
        while (matcher.find()) {
            rows.add(new String[]{matcher.group(1), matcher.group(2), matcher.group(3)});
            starts.add(matcher.start()); ends.add(matcher.end());
        }
        if (rows.isEmpty()) throw new IllegalArgumentException("types.h has no RE_TYPE declarations");
        DataTypeManager dtm = currentProgram.getDataTypeManager();
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < rows.size(); i++) {
            monitor.checkCancelled();
            String[] row = rows.get(i);
            int tx = currentProgram.startTransaction("Halo720 type " + row[0]);
            boolean commit = false;
            try (StandAloneDataTypeManager scratch = new StandAloneDataTypeManager("Halo720 parse", dtm.getDataOrganization())) {
                trust(row[1], row[2]);
                if (row[0].startsWith("q_") && !row[1].equals("provisional"))
                    throw new IllegalArgumentException("q_ types must remain provisional; rename after review");
                if (!seen.add(row[0])) throw new IllegalArgumentException("duplicate type " + row[0]);
                if (row[1].equals("provisional")) { skipped++; continue; }
                String declaration = text.substring(ends.get(i), i+1 < rows.size() ? starts.get(i+1) : text.length()).trim();
                DataType parsed = parseType(declaration, row[0], scratch, dtm);
                DataType existing = dtm.getDataType(parsed.getDataTypePath());
                if (existing != null && !existing.isEquivalent(parsed)) {
                    // Allow a git correction only if the stored type still matches
                    // the previous declaration this script applied. Preserve manual edits.
                    String previous = currentProgram.getOptions("Halo720 RE").getString("type." + row[0], "");
                    if (previous.isEmpty()) throw new IllegalArgumentException("different existing type " + row[0]);
                    try (StandAloneDataTypeManager prior = new StandAloneDataTypeManager("Halo720 previous", dtm.getDataOrganization())) {
                        if (!existing.isEquivalent(parseType(previous, row[0], prior, dtm)))
                            throw new IllegalArgumentException("manually changed existing type " + row[0]);
                    }
                }
                if (existing == null || !existing.isEquivalent(parsed))
                    dtm.resolve(parsed, DataTypeConflictHandler.REPLACE_HANDLER);
                currentProgram.getOptions("Halo720 RE").setString("type." + row[0], declaration);
                currentProgram.getOptions("Halo720 RE").setString("trust." + row[0], row[1] + ": " + row[2]);
                commit = true; accepted++;
            }
            catch (Exception ex) { conflict("type " + row[0], ex); }
            finally { currentProgram.endTransaction(tx, commit); }
        }
    }

    private void applyJumps(Path path) throws Exception {
        Map<Address, String> seen = new HashMap<>();
        int lineNumber = 0;
        for (String line : Files.readAllLines(path, StandardCharsets.UTF_8)) {
            lineNumber++;
            monitor.checkCancelled();
            if (line.isBlank() || line.startsWith("#") || line.startsWith("addr\t")) continue;
            int tx = currentProgram.startTransaction("Halo720 jump " + lineNumber);
            boolean commit = false;
            try {
                String[] row = line.split("\t", -1);
                if (row.length != 7) throw new IllegalArgumentException("expected 7 jump columns");
                trust(row[4], decode(row[5]));
                Address jump = address(row[0]);
                if (seen.putIfAbsent(jump, line) != null) throw new IllegalArgumentException("duplicate jump " + jump);
                if (row[3].equals("TODO") && row[4].equals("provisional")) { skipped++; continue; }
                if (!row[3].equals("fixed") || row[4].equals("provisional"))
                    throw new IllegalArgumentException("only reviewed fixed rows can be applied");
                Address table = address(row[1]);
                int count = Integer.parseInt(row[2]);
                if (count <= 0 || count > 4096) throw new IllegalArgumentException("case count out of range");
                ArrayList<Address> targets = new ArrayList<>();
                for (int n = 0; n < count; n++) {
                    long raw = Integer.toUnsignedLong(currentProgram.getMemory().getInt(table.add(4L*n)));
                    Address target = address(Long.toHexString(raw));
                    if (!currentProgram.getMemory().getExecuteSet().contains(target))
                        throw new IllegalArgumentException("case outside executable code " + target);
                    targets.add(target);
                }
                Instruction instruction = currentProgram.getListing().getInstructionAt(jump);
                Function function = currentProgram.getFunctionManager().getFunctionContaining(jump);
                if (instruction == null)
                    throw new RowProblem("computed jump is not disassembled " + jump);
                if (!instruction.getFlowType().isJump() || !instruction.getFlowType().isComputed())
                    throw new IllegalArgumentException("requires computed jump " + jump);
                if (function == null)
                    throw new RowProblem("no containing function for computed jump " + jump);
                // Compare the actual case labels rather than readOverride().getCases():
                // a BasicOverride has no recovered addressTable in Ghidra.
                SymbolTable symbols = currentProgram.getSymbolTable();
                Namespace override = HighFunction.findOverrideSpace(function);
                Namespace space = override == null ? null : HighFunction.findNamespace(symbols, override, "jmp_" + jump);
                Map<String, Address> existing = new HashMap<>();
                Address existingSwitch = null;
                if (space != null) {
                    SymbolIterator iterator = symbols.getSymbols(space);
                    while (iterator.hasNext()) {
                        Symbol symbol = iterator.next();
                        if (symbol.getName().startsWith("case_")) existing.put(symbol.getName(), symbol.getAddress());
                        if (symbol.getName().equals("switch")) existingSwitch = symbol.getAddress();
                    }
                }
                Map<String, Address> wanted = new HashMap<>();
                for (int n = 0; n < targets.size(); n++) wanted.put("case_" + n, targets.get(n));
                if (!existing.isEmpty() && !existing.equals(wanted)) throw new IllegalArgumentException("different existing switch override");
                if (existingSwitch != null && !existingSwitch.equals(jump))
                    throw new IllegalArgumentException("different existing switch address " + existingSwitch);
                // Ghidra's override stores case labels, not the source table VA.
                // Remember it for future runs; legacy overrides are checked against
                // the ordered targets read from this row's actual table bytes.
                String identity = table + ":" + targets;
                String key = "jump." + jump;
                String previous = currentProgram.getOptions("Halo720 RE").getString(key, "");
                if (!previous.isEmpty() && !previous.equals(identity))
                    throw new IllegalArgumentException("different previously applied table/targets");
                Set<Address> references = new HashSet<>();
                for (Reference ref : currentProgram.getReferenceManager().getReferencesFrom(jump)) {
                    if (ref.getReferenceType().isJump()) {
                        if (ref.getSource() == SourceType.USER_DEFINED && !targets.contains(ref.getToAddress()))
                            throw new IllegalArgumentException("different user jump reference " + ref.getToAddress());
                        // addMemoryReference may reuse an ANALYSIS reference
                        // without promoting its source; it still supplies flow.
                        references.add(ref.getToAddress());
                    }
                }
                boolean complete = existing.equals(wanted) && jump.equals(existingSwitch) &&
                    references.containsAll(targets) && bodyContainsCases(function, jump, targets);
                if (complete) {
                    currentProgram.getOptions("Halo720 RE").setString(key, identity);
                    commit = true; alreadyApplied++;
                    println("OK already-applied jump line " + lineNumber + ": " + jump + " table=" + table);
                    continue;
                }
                for (Address target : new LinkedHashSet<>(targets)) {
                    Function owner = currentProgram.getFunctionManager().getFunctionContaining(target);
                    if (owner != null && !owner.equals(function))
                        throw new RowProblem("case owned by another function " + target);
                    if (currentProgram.getListing().getInstructionAt(target) == null) {
                        DisassembleCommand cmd = new DisassembleCommand(target, currentProgram.getMemory().getExecuteSet(), true);
                        cmd.applyTo(currentProgram, monitor);
                        monitor.checkCancelled();
                        if (currentProgram.getListing().getInstructionAt(target) == null)
                            throw new RowProblem("cannot disassemble case " + target + ": " + cmd.getStatusMsg());
                    }
                }
                for (Address target : new LinkedHashSet<>(targets)) {
                    currentProgram.getReferenceManager().addMemoryReference(jump, target, RefType.COMPUTED_JUMP, SourceType.USER_DEFINED, 0);
                }
                if (existing.isEmpty() || existingSwitch == null) new JumpTable(jump, targets, true, 0).writeOverride(function);
                if (!bodyContainsCases(function, jump, targets)) {
                    // fixupFunctionBody returns false for an UNCHANGED body too,
                    // and can trim neighboring functions. Recover explicitly and
                    // let setBody reject overlap, preserving unrelated functions.
                    AddressSetView recovered = CreateFunctionCmd.getFunctionBody(currentProgram, function.getEntryPoint(), monitor);
                    monitor.checkCancelled();
                    if (recovered == null || recovered.isEmpty() || !recovered.contains(jump))
                        throw new RowProblem("cannot recover function body");
                    try { function.setBody(recovered); }
                    catch (OverlappingFunctionException ex) { throw new RowProblem("recovered body overlaps another function"); }
                    if (!bodyContainsCases(function, jump, targets))
                        throw new RowProblem("recovered body does not contain every case instruction");
                }
                String comment = "[RE trust=" + row[4] + " evidence=" + decode(row[5]) + "] " + decode(row[6]);
                String old = currentProgram.getListing().getComment(CommentType.PLATE, jump);
                if (old == null || !("\n" + old + "\n").contains("\n" + comment + "\n"))
                    currentProgram.getListing().setComment(jump, CommentType.PLATE, old == null || old.isEmpty() ? comment : old + "\n" + comment);
                currentProgram.getOptions("Halo720 RE").setString(key, identity);
                commit = true; accepted++;
            }
            catch (RowProblem ex) {
                monitor.checkCancelled();
                reported++;
                println("ROW_PROBLEM jump line " + lineNumber + ": " + ex.getMessage() + " (row rolled back)");
            }
            catch (Exception ex) { conflict("jump line " + lineNumber, ex); }
            finally { currentProgram.endTransaction(tx, commit); }
        }
    }

    private boolean bodyContainsCases(Function function, Address jump, List<Address> targets) {
        if (!function.getBody().contains(jump)) return false;
        for (Address target : targets) {
            Instruction instruction = currentProgram.getListing().getInstructionAt(target);
            if (instruction == null || !function.getBody().contains(instruction.getMinAddress(), instruction.getMaxAddress()))
                return false;
        }
        return true;
    }

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length != 2) throw new IllegalArgumentException("GhidraApplyKnowledge.java TYPES.h JUMPTABLES.tsv");
        end(true); // Independent top-level transactions, as in GhidraApplyNames.
        applyTypes(Paths.get(args[0]));
        applyJumps(Paths.get(args[1]));
        saveProgram(currentProgram);
        println("Knowledge saved: " + accepted + " accepted rows, " + skipped + " provisional/TODO skipped, " +
            alreadyApplied + " already-applied, " + reported + " row problems (rolled back), " + conflicts + " conflicts");
    }
}
