//go:build windows

package main

import (
	"os"
	"os/exec"
	"strconv"
	"syscall"
	"time"
	"unsafe"
)

// killTree ends pid and every process it started (taskkill /T /F); Process.Kill alone would leave grandchildren
// such as the git or sh a check spawned.
func killTree(pid int) error {
	err := exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(pid)).Run()
	if err != nil {
		if p, e := os.FindProcess(pid); e == nil {
			return p.Kill()
		}
	}
	return err
}

var (
	k32           = syscall.NewLazyDLL("kernel32.dll")
	pCreateJob    = k32.NewProc("CreateJobObjectW")
	pAssignJob    = k32.NewProc("AssignProcessToJobObject")
	pQueryJob     = k32.NewProc("QueryInformationJobObject")
	jobAccounting = 1 // JobObjectBasicAccountingInformation
)

// jobTimes is JOBOBJECT_BASIC_ACCOUNTING_INFORMATION (times in 100 ns units).
type jobTimes struct {
	user, kernel, periodUser, periodKernel int64
	faults, processes, active, terminated    uint32
}

// trackTree puts the just-started process into a job object, so the job's accounting holds the CPU time of the process
// and every process it started, finished ones included. The returned function reads it (and closes the job); where the
// job cannot be made or joined it gives the child's own time.
func trackTree(pid int) func(*os.ProcessState) time.Duration {
	job, _, _ := pCreateJob.Call(0, 0)
	if job == 0 {
		return cpuOf
	}
	h, err := syscall.OpenProcess(0x0100|0x0001, false, uint32(pid)) // PROCESS_SET_QUOTA | PROCESS_TERMINATE
	ok := false
	if err == nil {
		r, _, _ := pAssignJob.Call(job, uintptr(h))
		ok = r != 0
		syscall.CloseHandle(h)
	}
	return func(ps *os.ProcessState) time.Duration {
		defer syscall.CloseHandle(syscall.Handle(job))
		var t jobTimes
		if r, _, _ := pQueryJob.Call(job, uintptr(jobAccounting), uintptr(unsafe.Pointer(&t)), unsafe.Sizeof(t), 0); !ok || r == 0 {
			return cpuOf(ps)
		}
		return time.Duration(t.user+t.kernel) * 100
	}
}
