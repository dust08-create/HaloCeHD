//go:build windows

package main

import (
	"os"
	"os/exec"
	"strconv"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

var (
	k32        = syscall.NewLazyDLL("kernel32.dll")
	pCreateJob = k32.NewProc("CreateJobObjectW")
	pAssignJob = k32.NewProc("AssignProcessToJobObject")
	pQueryJob  = k32.NewProc("QueryInformationJobObject")
	pSetJob    = k32.NewProc("SetInformationJobObject")
	pTermJob   = k32.NewProc("TerminateJobObject")
	jobs       sync.Map // pid -> job handle, while the process runs under runTracked
)

// pidAliveOS is true while a process with this pid runs: OpenProcess fails with ERROR_INVALID_PARAMETER for a pid that is gone, and
// a handle to an exited process (kept open by someone) reports an exit code other than STILL_ACTIVE. Access denied means it exists.
func pidAliveOS(pid int) bool {
	h, err := syscall.OpenProcess(0x1000, false, uint32(pid)) // PROCESS_QUERY_LIMITED_INFORMATION
	if err != nil {
		return err == syscall.ERROR_ACCESS_DENIED
	}
	defer syscall.CloseHandle(h)
	var code uint32
	if syscall.GetExitCodeProcess(h, &code) != nil {
		return true
	}
	return code == 259 // STILL_ACTIVE
}

// ownCPU is the CPU time (user + kernel) this process has used.
func ownCPU() time.Duration {
	var c, x, k, u syscall.Filetime
	if syscall.GetProcessTimes(syscall.Handle(^uintptr(0)), &c, &x, &k, &u) != nil {
		return 0
	}
	return time.Duration(int64(k.HighDateTime)<<32|int64(k.LowDateTime))*100 + time.Duration(int64(u.HighDateTime)<<32|int64(u.LowDateTime))*100
}

// killTree ends pid and every process it started: the job's processes when pid runs in one, else taskkill /T /F.
func killTree(pid int) error {
	// If done() closed the job first, TerminateJobObject fails and taskkill runs on an exited pid: narrow, accepted.
	if j, ok := jobs.Load(pid); ok {
		if r, _, _ := pTermJob.Call(j.(uintptr), 1); r != 0 {
			return nil
		}
	}
	err := exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(pid)).Run()
	if err != nil {
		if p, e := os.FindProcess(pid); e == nil {
			return p.Kill()
		}
	}
	return err
}

// trackTree puts the just-started process into a job object that dies with its last handle (a killed gate leaves no compile
// or test children), whose accounting holds the CPU time of the process and every process it started, finished ones
// included. The process runs for a moment before it is assigned: what it spent then, and any child it started then (which
// escapes the job), is not counted; a suspended start would need the thread handle that os/exec does not give. cpu reads
// the time; done closes the job. Where the job cannot be made or joined, cpu gives the child's own time.
func trackTree(pid int) (stats func(*os.ProcessState) (time.Duration, int64), done func()) {
	fallback := func(ps *os.ProcessState) (time.Duration, int64) { return cpuOf(ps), 0 }
	job, _, _ := pCreateJob.Call(0, 0)
	if job == 0 {
		return fallback, func() {}
	}
	done = func() { jobs.Delete(pid); syscall.CloseHandle(syscall.Handle(job)) }
	var lim [144]byte // JOBOBJECT_EXTENDED_LIMIT_INFORMATION; LimitFlags (offset 16) = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
	*(*uint32)(unsafe.Pointer(&lim[16])) = 0x2000
	h, err := syscall.OpenProcess(0x0100|0x0001, false, uint32(pid)) // PROCESS_SET_QUOTA | PROCESS_TERMINATE
	if err != nil {
		return fallback, done
	}
	defer syscall.CloseHandle(h)
	set, _, _ := pSetJob.Call(job, 9, uintptr(unsafe.Pointer(&lim)), unsafe.Sizeof(lim))
	if r, _, _ := pAssignJob.Call(job, uintptr(h)); set == 0 || r == 0 {
		return fallback, done
	}
	jobs.Store(pid, job)
	return func(ps *os.ProcessState) (time.Duration, int64) {
		var t [6]int64 // JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: total user and kernel time, 100 ns units, then counters
		d := cpuOf(ps)
		if r, _, _ := pQueryJob.Call(job, 1, uintptr(unsafe.Pointer(&t)), unsafe.Sizeof(t), 0); r != 0 {
			d = time.Duration(t[0]+t[1]) * 100
		}
		var ext [144]byte // JOBOBJECT_EXTENDED_LIMIT_INFORMATION: PeakProcessMemoryUsed@128, PeakJobMemoryUsed@136
		var kb int64
		if r, _, _ := pQueryJob.Call(job, 9, uintptr(unsafe.Pointer(&ext)), unsafe.Sizeof(ext), 0); r != 0 {
			peak := *(*uintptr)(unsafe.Pointer(&ext[136]))
			if peak == 0 {
				peak = *(*uintptr)(unsafe.Pointer(&ext[128]))
			}
			kb = int64(peak / 1024)
		}
		return d, kb
	}, done
}
