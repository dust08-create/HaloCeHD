// Synthetic x86 switches for test_re_tools.py's optional real-Ghidra test.
// Only run on the disposable project copy created by that test.
// @category Halo720
import java.util.*;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.*;
import ghidra.program.model.data.DWordDataType;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.pcode.*;
import ghidra.program.model.symbol.*;

public class ReApplyFixture extends GhidraScript {
    private Address at(long offset) { return toAddr(0x70000000L + offset); }
    private void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
    public void run() throws Exception {
        String mode = getScriptArgs()[0];
        if (mode.equals("setup")) {
            MemoryBlock code = currentProgram.getMemory().createInitializedBlock("re_apply_test", at(0), 0x1000, (byte)0xcc, monitor, false);
            code.setExecute(true);
            currentProgram.getMemory().createInitializedBlock("re_apply_test_data", at(0x2000), 0x100, (byte)0, monitor, false).setExecute(false);
            for (int slot : new int[]{0, 1, 2, 3, 6}) {
                long base = slot * 0x100;
                byte[] jump = {(byte)0xff, 0x24, (byte)0x85, 0, 0, 0, 0};
                int table = (int)at(base + 0x80).getOffset();
                for (int b = 0; b < 4; b++) jump[3+b] = (byte)(table >>> (8*b));
                currentProgram.getMemory().setBytes(at(base), jump);
                for (int offset : new int[]{0x10, 0x20, 0x30}) currentProgram.getMemory().setByte(at(base + offset), (byte)0xc3);
                // Reverse the targets so slot 1 disassembles one before hitting
                // defined data at the second: rollback must undo that first change.
                currentProgram.getMemory().setInt(at(base + 0x80), (int)at(base + 0x20).getOffset());
                currentProgram.getMemory().setInt(at(base + 0x84), (int)at(base + 0x10).getOffset());
                currentProgram.getMemory().setInt(at(base + 0x88), (int)at(base + 0x20).getOffset());
                for (int offset = 0; offset < 12; offset += 4)
                    currentProgram.getMemory().setInt(at(base+0x90+offset), currentProgram.getMemory().getInt(at(base+0x80+offset)));
                require(disassemble(at(base)), "fixture jump disassembly");
                Address entry = slot == 6 ? at(base-0x10) : at(base);
                AddressSet body = new AddressSet(at(base), at(base+6));
                body.add(entry);
                Function f = currentProgram.getFunctionManager().createFunction("re_apply_test_" + slot, entry, body, SourceType.USER_DEFINED);
                if (slot == 0) currentProgram.getReferenceManager().addMemoryReference(at(base), at(base+0x20), RefType.COMPUTED_JUMP, SourceType.ANALYSIS, 0);
                if (slot == 1) createData(at(base+0x10), DWordDataType.dataType);
                if (slot == 2) currentProgram.getMemory().setInt(at(base+0x80), (int)at(0x2000).getOffset());
                if (slot == 3) new JumpTable(at(base), new ArrayList<>(List.of(at(base+0x30))), true, 0).writeOverride(f);
            }
            Namespace imports = currentProgram.getSymbolTable().createNameSpace(null, "re_apply_imports", SourceType.USER_DEFINED);
            currentProgram.getSymbolTable().createLabel(at(0x2000), "re_apply_scoped_name", SourceType.USER_DEFINED);
            for (int slot = 4; slot <= 5; slot++) {
                Address entry = at(slot*0x100);
                currentProgram.getMemory().setByte(entry, (byte)0xc3);
                require(disassemble(entry), "fixture named function disassembly");
                Function named = currentProgram.getFunctionManager().createFunction(slot == 4 ? "re_apply_scoped_name" : "re_apply_manual", entry, new AddressSet(entry), SourceType.USER_DEFINED);
                if (slot == 4) named.setParentNamespace(imports);
            }
        }
        else if (mode.equals("verify")) {
            Function f = currentProgram.getFunctionManager().getFunctionAt(at(0));
            require(f.getBody().contains(at(0x10)) && f.getBody().contains(at(0x20)), "cases recovered into function body");
            require(currentProgram.getListing().getInstructionAt(at(0x10)) != null, "undefined case disassembled");
            require(!currentProgram.getOptions("Halo720 RE").getString("jump." + at(0), "").isEmpty(), "identity recorded");
            String comment = currentProgram.getListing().getComment(CommentType.PLATE, at(0));
            require(comment != null && comment.indexOf("[RE trust=") == comment.lastIndexOf("[RE trust="), "comment appended once");
            require(currentProgram.getListing().getInstructionAt(at(0x120)) == null, "failed row disassembly rolled back");
            require(currentProgram.getListing().getDefinedDataAt(at(0x110)) != null, "defined data preserved");
            for (Reference ref : currentProgram.getReferenceManager().getReferencesFrom(at(0x100)))
                require(!ref.getReferenceType().isJump() || ref.getSource() != SourceType.USER_DEFINED, "failed row references rolled back");
            require(currentProgram.getOptions("Halo720 RE").getString("jump." + at(0x100), "").isEmpty(), "failed row identity rolled back");
            Function failed = currentProgram.getFunctionManager().getFunctionAt(at(0x100));
            require(failed.getBody().getNumAddresses() == 7, "failed row body unchanged");
            require(HighFunction.findOverrideSpace(failed) == null, "failed row override rolled back");
            Function unrecovered = currentProgram.getFunctionManager().getFunctionAt(at(0x5f0));
            require(unrecovered.getBody().getNumAddresses() == 8, "unrecovered function body preserved");
            require(HighFunction.findOverrideSpace(unrecovered) == null, "unrecovered override rolled back");
            require(currentProgram.getListing().getInstructionAt(at(0x620)) == null, "unrecovered disassembly rolled back");
            for (Reference ref : currentProgram.getReferenceManager().getReferencesFrom(at(0x600)))
                require(!ref.getReferenceType().isJump() || ref.getSource() != SourceType.USER_DEFINED, "unrecovered references rolled back");
            require(currentProgram.getFunctionManager().getFunctionAt(at(0x500)).getName().equals("re_apply_manual"), "conflicting manual name preserved");
        }
        else throw new IllegalArgumentException("setup|verify");
        println("RE fixture " + mode + " complete");
    }
}
