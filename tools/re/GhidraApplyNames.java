// Apply legacy or provenance-bearing name/signature/comment rows; skip provisional knowledge.
// @category Halo720
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import ghidra.app.cmd.function.ApplyFunctionSignatureCmd;
import ghidra.app.script.GhidraScript;
import ghidra.app.util.parser.FunctionSignatureParser;
import ghidra.framework.options.Options;
import ghidra.program.model.address.Address;
import ghidra.program.model.data.FunctionDefinitionDataType;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;

public class GhidraApplyNames extends GhidraScript {
    private String signatureState(Function function) {
        return function.getSignature().getPrototypeString(true) + "|" + function.getCallingConventionName() +
            "|custom=" + function.hasCustomVariableStorage() + "|noreturn=" + function.hasNoReturn();
    }

    private static String unescape(String s) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\' && i + 1 < s.length()) {
                char next = s.charAt(i + 1);
                if (next == 'n' || next == 'r' || next == 't' || next == '\\') {
                    b.append(next == 'n' ? '\n' : next == 'r' ? '\r' : next == 't' ? '\t' : '\\');
                    i++;
                    continue;
                }
            }
            b.append(c);
        }
        return b.toString();
    }

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length != 1) throw new IllegalArgumentException("GhidraApplyNames.java NAMES.tsv");
        // GhidraScript opens an outer transaction. End it so each row below
        // can roll back independently; aborting a nested transaction aborts all.
        end(true);
        FunctionManager fm = currentProgram.getFunctionManager();
        SymbolTable symbols = currentProgram.getSymbolTable();
        Options managed = currentProgram.getOptions("Halo720 RE");
        FunctionSignatureParser parser = new FunctionSignatureParser(currentProgram.getDataTypeManager(), null);
        Map<Address, String> seen = new HashMap<>();
        int applied = 0, conflicts = 0, lineNumber = 0;
        for (String line : Files.readAllLines(Paths.get(args[0]), StandardCharsets.UTF_8)) {
            lineNumber++;
            monitor.checkCancelled();
            if (line.isBlank() || line.startsWith("#")) continue;
            String[] fields = line.split("\t", -1);
            if (fields[0].equalsIgnoreCase("addr")) continue;
            int transaction = currentProgram.startTransaction("Halo720 name row " + lineNumber);
            boolean commit = false;
            try {
                if (fields.length < 2 || (fields.length > 4 && fields.length != 6 && fields.length != 7) || fields[1].isBlank()) {
                    throw new IllegalArgumentException("expected 2..4 legacy cells or addr/name/signature/comment/trust/evidence[/kind]");
                }
                if (fields.length == 7 && !Set.of("func", "data", "label", "unknown").contains(fields[6]))
                    throw new IllegalArgumentException("invalid kind");
                String trust = fields.length >= 6 ? fields[4] : "reviewed";
                String evidence = fields.length >= 6 ? unescape(fields[5]) : "legacy names input";
                if (!Set.of("hw-verified", "reviewed", "provisional").contains(trust) || evidence.isBlank()) {
                    throw new IllegalArgumentException("invalid trust or empty evidence");
                }
                if (fields.length >= 6 && fields[1].startsWith("q_") && !trust.equals("provisional"))
                    throw new IllegalArgumentException("q_ names must remain provisional; rename after review");
                if (trust.equals("provisional") || fields[1].startsWith("q_")) {
                    println("SKIP provisional line " + lineNumber + ": " + fields[1] + " evidence=" + evidence);
                    continue;
                }
                String raw = fields[0].trim().replaceFirst("(?i)^0x", "");
                if (!raw.matches("[0-9a-fA-F]+")) throw new IllegalArgumentException("invalid hex address");
                Address a = currentProgram.getAddressFactory().getDefaultAddressSpace().getAddress(Long.parseUnsignedLong(raw, 16));
                if (!currentProgram.getMemory().contains(a)) throw new IllegalArgumentException("unmapped address " + a);
                String name = unescape(fields[1]);
                String previous = seen.putIfAbsent(a, line);
                if (previous != null && !previous.equals(line)) {
                    throw new IllegalArgumentException("different rows at " + a + ": " + previous);
                }
                Function f = fm.getFunctionAt(a); // Interior addresses get labels, never rename the containing function.
                String signatureBefore = f == null ? "" : signatureState(f);
                Symbol existing = f != null ? f.getSymbol() : symbols.getPrimarySymbol(a);
                if (existing != null && existing.getSource() == SourceType.USER_DEFINED && !existing.getName().equals(name) &&
                    !existing.getName().equals(managed.getString("name." + a, ""))) {
                    throw new IllegalArgumentException("user name at " + a + " is " + existing.getName() + ", requested " + name);
                }
                // Only compare global homonyms when writing in Global. Imported
                // kernel thunks legitimately share names with their global IAT
                // labels (e.g. xboxkrnl.exe::DbgPrint vs Global::DbgPrint).
                SymbolIterator homonyms = symbols.getSymbols(name);
                while (homonyms.hasNext()) {
                    Symbol other = homonyms.next();
                    if ((f == null || f.getParentNamespace().isGlobal()) &&
                        other.getParentNamespace().isGlobal() && !other.getAddress().equals(a)) {
                        throw new IllegalArgumentException("name " + name + " already at " + other.getAddress());
                    }
                }
                String signature = fields.length > 2 ? unescape(fields[2]).trim() : "";
                if (!signature.isEmpty() && f == null) throw new IllegalArgumentException("signature requires an existing function entry at " + a);
                if (f != null) {
                    if (!f.getName().equals(name)) f.setName(name, SourceType.USER_DEFINED);
                }
                else {
                    Symbol label = symbols.createLabel(a, name, SourceType.USER_DEFINED);
                    label.setPrimary();
                }
                if (!signature.isEmpty()) {
                    // The 12.1 parser handles C types/parameters, not ABI tokens.
                    Matcher cc = Pattern.compile("\\b__(?:cdecl|stdcall|fastcall|thiscall)\\b").matcher(signature);
                    String convention = cc.find() ? cc.group() : f.getCallingConventionName();
                    FunctionDefinitionDataType parsed = parser.parse(f.getSignature(), cc.replaceAll(""));
                    // An explicit "undefined" return means the retail RE notes did not document
                    // the return contract; preserve Ghidra's existing return type.
                    if (signature.matches("^undefined\\b.*")) parsed.setReturnType(f.getReturnType());
                    parsed.setCallingConvention(convention);
                    parsed.setNoReturn(f.hasNoReturn());
                    if (!parsed.getName().equals(name)) throw new IllegalArgumentException("signature name differs from name column");
                    if (!f.getSignature().isEquivalentSignature(parsed) ||
                        !f.getSignature().getPrototypeString(true).equals(parsed.getPrototypeString(true))) {
                        if (f.hasCustomVariableStorage() || (f.getSignatureSource() == SourceType.USER_DEFINED &&
                            !signatureBefore.equals(managed.getString("signature." + a, ""))))
                            throw new IllegalArgumentException("different user signature at " + a);
                        ApplyFunctionSignatureCmd cmd = new ApplyFunctionSignatureCmd(a, parsed, SourceType.USER_DEFINED);
                        if (!cmd.applyTo(currentProgram, monitor)) throw new IllegalArgumentException(cmd.getStatusMsg());
                    }
                    managed.setString("signature." + a, signatureState(f));
                }
                if (fields.length >= 6 || (fields.length > 3 && !fields[3].isEmpty())) {
                    String comment = fields.length > 3 ? unescape(fields[3]) : "";
                    if (fields.length >= 6) comment = "[RE trust=" + trust + " evidence=" + evidence + "]" +
                        (comment.isEmpty() ? "" : "\n" + comment);
                    String old = currentProgram.getListing().getComment(CommentType.PLATE, a);
                    // Append once, preserving unrelated existing notes.
                    if (old == null || !("\n" + old + "\n").contains("\n" + comment + "\n")) {
                        currentProgram.getListing().setComment(a, CommentType.PLATE,
                            old == null || old.isEmpty() ? comment : old + "\n" + comment);
                    }
                }
                managed.setString("name." + a, name);
                commit = true;
                applied++;
            }
            catch (Exception ex) {
                monitor.checkCancelled();
                conflicts++;
                printerr("CONFLICT line " + lineNumber + ": " + ex.getMessage());
            }
            finally {
                currentProgram.endTransaction(transaction, commit);
            }
        }
        saveProgram(currentProgram);
        println("Names saved: " + applied + " accepted rows, " + conflicts + " conflicts (skipped, row rolled back)");
    }
}
