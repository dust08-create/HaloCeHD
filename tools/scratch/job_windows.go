//go:build windows

package main

import (
	"fmt"
	"runtime"
	"syscall"
	"unsafe"
)

// The Windows Job Object that holds the script and everything it starts (D-proc-238 points 2 to 4). The job is made
// first with kill-on-close (no job, no run); the child is created suspended, put into the job and only then resumed, so
// it cannot start a grandchild outside. No breakaway flag is set, so CREATE_BREAKAWAY_FROM_JOB inside fails. Nested
// jobs (the launcher itself may sit in the desktop app's job) work from Windows 8.

var (
	k32  = syscall.NewLazyDLL("kernel32.dll")
	ntdl = syscall.NewLazyDLL("ntdll.dll")

	pCreateJob   = k32.NewProc("CreateJobObjectW")
	pSetInfo     = k32.NewProc("SetInformationJobObject")
	pQueryInfo   = k32.NewProc("QueryInformationJobObject")
	pAssign      = k32.NewProc("AssignProcessToJobObject")
	pTerminate   = k32.NewProc("TerminateJobObject")
	pSetCP       = k32.NewProc("SetConsoleOutputCP")
	pGetAffinity = k32.NewProc("GetProcessAffinityMask")
	pResume      = ntdl.NewProc("NtResumeProcess")
)

const (
	jobBasicAccounting = 1
	jobExtendedLimit   = 9
	jobCPURate         = 15

	limAffinity     = 0x00000010
	limJobMemory    = 0x00000200
	limKillOnClose  = 0x00002000
	cpuRateEnable   = 0x1
	cpuRateHardCap  = 0x4
	procSetQuota    = 0x0100
	procTerminate   = 0x0001
	procSuspendRes  = 0x0800
	procQueryInfo   = 0x0400
	procQueryLimit  = 0x1000
	procSynchronize = 0x00100000
)

type basicLimit struct {
	PerProcessUserTime int64
	PerJobUserTime     int64
	LimitFlags         uint32
	MinWorkingSet      uintptr
	MaxWorkingSet      uintptr
	ActiveProcessLimit uint32
	Affinity           uintptr
	PriorityClass      uint32
	SchedulingClass    uint32
}

type extLimit struct {
	Basic    basicLimit
	IO       [6]uint64
	ProcMem  uintptr
	JobMem   uintptr
	PeakProc uintptr
	PeakJob  uintptr
}

type acct struct {
	User, Kernel, PUser, PKernel int64
	Faults, Total, Active, Term  uint32
}

type cpuRate struct {
	Flags uint32
	Rate  uint32
}

// Job is the handle of one job object.
type Job struct{ h syscall.Handle }

// jobLimits says what NewJob could not set; kill-on-close is not in the list because a job without it is not made.
type jobLimits struct {
	Notes []string
}

func callErr(r uintptr, e error, what string) error {
	if r == 0 {
		return fmt.Errorf("%s: %v", what, e)
	}
	return nil
}

func setExt(h syscall.Handle, e *extLimit) error {
	r, _, err := pSetInfo.Call(uintptr(h), jobExtendedLimit, uintptr(unsafe.Pointer(e)), unsafe.Sizeof(*e))
	return callErr(r, err, "SetInformationJobObject(limits)")
}

// NewJob makes the job with kill-on-close, the memory limit and the CPU cap of cpus threads. A kill-on-close failure is
// an error; the other limits that fail are reported in the notes.
func NewJob(memBytes uint64, cpus int) (*Job, jobLimits, error) {
	var lim jobLimits
	r, _, err := pCreateJob.Call(0, 0)
	if r == 0 {
		return nil, lim, fmt.Errorf("CreateJobObject: %v", err)
	}
	j := &Job{h: syscall.Handle(r)}
	e := &extLimit{}
	e.Basic.LimitFlags = limKillOnClose
	if err := setExt(j.h, e); err != nil {
		syscall.CloseHandle(j.h)
		return nil, lim, fmt.Errorf("cannot set kill-on-close (the launcher may sit in a job that forbids it): %v", err)
	}
	if memBytes > 0 {
		e.Basic.LimitFlags |= limJobMemory
		e.JobMem = uintptr(memBytes)
		if err := setExt(j.h, e); err != nil {
			e.Basic.LimitFlags &^= limJobMemory
			e.JobMem = 0
			lim.Notes = append(lim.Notes, "memory limit not set: "+err.Error())
		}
	}
	// CPU cap: a hard rate cap, not affinity. The cap is a share of all cores for the whole tree, so one script that
	// starts several processes stays under it together, and no single core is pinned (the desktop app keeps its own).
	// Affinity is the fallback when the rate cap is refused (a parent job with its own rate control).
	if n := runtime.NumCPU(); cpus > 0 && cpus < n {
		c := cpuRate{Flags: cpuRateEnable | cpuRateHardCap, Rate: uint32(cpus * 10000 / n)}
		r, _, err := pSetInfo.Call(uintptr(j.h), jobCPURate, uintptr(unsafe.Pointer(&c)), unsafe.Sizeof(c))
		if e1 := callErr(r, err, "CPU rate cap"); e1 != nil {
			if mask := lowCores(cpus); mask != 0 {
				e.Basic.LimitFlags |= limAffinity
				e.Basic.Affinity = mask
				if e2 := setExt(j.h, e); e2 != nil {
					e.Basic.LimitFlags &^= limAffinity
					lim.Notes = append(lim.Notes, "CPU cap NOT set: "+e1.Error()+"; affinity: "+e2.Error())
				} else {
					lim.Notes = append(lim.Notes, "CPU rate cap refused ("+e1.Error()+"); using affinity to the first cores instead")
				}
			} else {
				lim.Notes = append(lim.Notes, "CPU cap NOT set: "+e1.Error())
			}
		}
	}
	return j, lim, nil
}

func lowCores(n int) uintptr {
	var pm, sm uintptr
	h, _ := syscall.GetCurrentProcess()
	r, _, _ := pGetAffinity.Call(uintptr(h), uintptr(unsafe.Pointer(&pm)), uintptr(unsafe.Pointer(&sm)))
	if r == 0 {
		return 0
	}
	var out uintptr
	for b := uint(0); b < 64 && n > 0; b++ {
		if pm&(1<<b) != 0 {
			out |= 1 << b
			n--
		}
	}
	return out
}

// Adopt puts the (still suspended) process pid into the job and resumes it. On any failure the process is killed.
func (j *Job) Adopt(pid int) error {
	h, err := syscall.OpenProcess(procSetQuota|procTerminate|procSuspendRes|procQueryInfo, false, uint32(pid))
	if err != nil {
		return fmt.Errorf("OpenProcess: %v", err)
	}
	defer syscall.CloseHandle(h)
	r, _, e := pAssign.Call(uintptr(j.h), uintptr(h))
	if r == 0 {
		syscall.TerminateProcess(h, 1)
		return fmt.Errorf("AssignProcessToJobObject: %v (nested job refused?)", e)
	}
	r, _, _ = pResume.Call(uintptr(h))
	if r != 0 { // NTSTATUS, 0 = success
		syscall.TerminateProcess(h, 1)
		return fmt.Errorf("NtResumeProcess: status 0x%x", r)
	}
	return nil
}

// CPUTime is the CPU time (user + kernel, 100 ns units) of every process the job ever held.
func (j *Job) CPUTime() int64 {
	var a acct
	r, _, _ := pQueryInfo.Call(uintptr(j.h), jobBasicAccounting, uintptr(unsafe.Pointer(&a)), unsafe.Sizeof(a), 0)
	if r == 0 {
		return 0
	}
	return a.User + a.Kernel
}

// Kill ends every process in the job and closes the handle (kill-on-close would do the same).
func (j *Job) Kill() {
	pTerminate.Call(uintptr(j.h), 1)
	syscall.CloseHandle(j.h)
}

// parentPID is the process id of the process that started this one, and its creation time.
func parentPID() (uint32, bool) {
	snap, err := syscall.CreateToolhelp32Snapshot(syscall.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return 0, false
	}
	defer syscall.CloseHandle(snap)
	var pe syscall.ProcessEntry32
	pe.Size = uint32(unsafe.Sizeof(pe))
	me := uint32(syscall.Getpid())
	for err = syscall.Process32First(snap, &pe); err == nil; err = syscall.Process32Next(snap, &pe) {
		if pe.ProcessID == me {
			return pe.ParentProcessID, true
		}
	}
	return 0, false
}

func startTime(h syscall.Handle) (int64, bool) {
	var c, x, k, u syscall.Filetime
	if syscall.GetProcessTimes(h, &c, &x, &k, &u) != nil {
		return 0, false
	}
	return int64(c.HighDateTime)<<32 | int64(c.LowDateTime), true
}

// WatchParent calls gone() when the process that started the launcher ends (the calling shell died). It returns a note
// when it cannot watch. A parent that started after us (its id was reused) is not watched.
func WatchParent(gone func()) (note string) {
	ppid, ok := parentPID()
	if !ok || ppid == 0 {
		return "calling shell not found, not watched"
	}
	h, err := syscall.OpenProcess(procSynchronize|procQueryLimit, false, ppid)
	if err != nil {
		if err == syscall.Errno(87) {
			gone()
			return ""
		}
		return fmt.Sprintf("calling shell (pid %d) cannot be watched: %v", ppid, err)
	}
	me, _ := syscall.GetCurrentProcess()
	pt, ok1 := startTime(h)
	mt, ok2 := startTime(me)
	if ok1 && ok2 && pt > mt {
		syscall.CloseHandle(h)
		return ""
	}
	go func() {
		syscall.WaitForSingleObject(h, syscall.INFINITE)
		gone()
	}()
	return ""
}

// SetUTF8Console switches a real console to UTF-8 output; it does nothing for a pipe.
func SetUTF8Console() { pSetCP.Call(65001) }
