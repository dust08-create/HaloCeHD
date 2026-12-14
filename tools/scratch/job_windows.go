//go:build windows

package main

import (
	"fmt"
	"runtime"
	"strings"
	"syscall"
	"unsafe"
)

// The Windows Job Object that holds the script and everything it starts (D-proc-238 points 2 to 4). The job is made
// first with kill-on-close (no job, no run); the child is created inside it in one step (CreateProcessW with the job list
// attribute), so it is never outside, not even for an instant. No breakaway flag is set, so CREATE_BREAKAWAY_FROM_JOB fails. Nested
// jobs (the launcher itself may sit in the desktop app's job) work; the job list attribute needs Windows 10.

var (
	k32 = syscall.NewLazyDLL("kernel32.dll")

	pCreateJob   = k32.NewProc("CreateJobObjectW")
	pSetInfo     = k32.NewProc("SetInformationJobObject")
	pQueryInfo   = k32.NewProc("QueryInformationJobObject")
	pTerminate   = k32.NewProc("TerminateJobObject")
	pSetCP       = k32.NewProc("SetConsoleOutputCP")
	pGetAffinity = k32.NewProc("GetProcessAffinityMask")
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

type startupInfoEx struct {
	syscall.StartupInfo
	AttrList uintptr
}

const (
	attrJobList    = 0x0002000D // PROC_THREAD_ATTRIBUTE_JOB_LIST (Windows 10 and later)
	attrHandleList = 0x00020002 // PROC_THREAD_ATTRIBUTE_HANDLE_LIST

	createExtStartup  = 0x00080000
	createUnicodeEnv  = 0x00000400
	createBelowNormal = 0x00004000
	createNoWindow    = 0x08000000
)

var (
	pCreateProcess = k32.NewProc("CreateProcessW")
	pInitAttr      = k32.NewProc("InitializeProcThreadAttributeList")
	pUpdateAttr    = k32.NewProc("UpdateProcThreadAttribute")
	pDeleteAttr    = k32.NewProc("DeleteProcThreadAttributeList")
)

// envBlock is the UTF-16 environment block of the entries; for a name given twice the last one wins.
func envBlock(env []string) ([]uint16, error) {
	last := map[string]int{}
	for i, e := range env {
		if k, _, ok := strings.Cut(e[min(1, len(e)):], "="); ok {
			last[strings.ToUpper(e[:1]+k)] = i
		}
	}
	var b []uint16
	for i, e := range env {
		k, _, ok := strings.Cut(e[min(1, len(e)):], "=")
		if !ok || last[strings.ToUpper(e[:1]+k)] != i {
			continue
		}
		if strings.IndexByte(e, 0) >= 0 {
			return nil, fmt.Errorf("environment entry with a NUL byte")
		}
		u, _ := syscall.UTF16FromString(e)
		b = append(b, u...)
	}
	return append(b, 0), nil
}

// Spawn creates the process inside the job in one step: CreateProcessW with PROC_THREAD_ATTRIBUTE_JOB_LIST, so there
// is no moment in which it runs, or exists, outside the job (a launcher killed at any instant leaves nothing). Only the
// two given handles are inherited (PROC_THREAD_ATTRIBUTE_HANDLE_LIST). The process is not suspended and has no
// breakaway right. Returns the process handle (the caller closes it) and the pid.
func (j *Job) Spawn(app string, args []string, env []string, dir string, stdin, stdout syscall.Handle) (syscall.Handle, int, error) {
	cl := syscall.EscapeArg(app)
	for _, a := range args {
		cl += " " + syscall.EscapeArg(a)
	}
	cmd, err := syscall.UTF16PtrFromString(cl)
	if err != nil {
		return 0, 0, err
	}
	app16, err := syscall.UTF16PtrFromString(app)
	if err != nil {
		return 0, 0, err
	}
	dir16, err := syscall.UTF16PtrFromString(dir)
	if err != nil {
		return 0, 0, err
	}
	eb, err := envBlock(env)
	if err != nil {
		return 0, 0, err
	}
	for _, h := range []syscall.Handle{stdin, stdout} {
		if err := syscall.SetHandleInformation(h, syscall.HANDLE_FLAG_INHERIT, syscall.HANDLE_FLAG_INHERIT); err != nil {
			return 0, 0, fmt.Errorf("SetHandleInformation: %v", err)
		}
	}
	var size uintptr
	pInitAttr.Call(0, 2, 0, uintptr(unsafe.Pointer(&size))) // fails with the size needed
	if size == 0 {
		return 0, 0, fmt.Errorf("InitializeProcThreadAttributeList: no size")
	}
	buf := make([]uintptr, (size+7)/8)
	list := uintptr(unsafe.Pointer(&buf[0]))
	if r, _, e := pInitAttr.Call(list, 2, 0, uintptr(unsafe.Pointer(&size))); r == 0 {
		return 0, 0, fmt.Errorf("InitializeProcThreadAttributeList: %v", e)
	}
	defer pDeleteAttr.Call(list)
	jobs := []syscall.Handle{j.h}
	if r, _, e := pUpdateAttr.Call(list, 0, attrJobList, uintptr(unsafe.Pointer(&jobs[0])), unsafe.Sizeof(jobs[0])*uintptr(len(jobs)), 0, 0); r == 0 {
		return 0, 0, fmt.Errorf("job list attribute (needs Windows 10 or later): %v", e)
	}
	inherit := []syscall.Handle{stdin, stdout}
	if r, _, e := pUpdateAttr.Call(list, 0, attrHandleList, uintptr(unsafe.Pointer(&inherit[0])), unsafe.Sizeof(inherit[0])*uintptr(len(inherit)), 0, 0); r == 0 {
		return 0, 0, fmt.Errorf("handle list attribute: %v", e)
	}
	si := startupInfoEx{AttrList: list}
	si.Cb = uint32(unsafe.Sizeof(si))
	si.Flags = syscall.STARTF_USESTDHANDLES
	si.StdInput, si.StdOutput, si.StdErr = stdin, stdout, stdout
	var pi syscall.ProcessInformation
	r, _, e := pCreateProcess.Call(uintptr(unsafe.Pointer(app16)), uintptr(unsafe.Pointer(cmd)), 0, 0, 1,
		createExtStartup|createUnicodeEnv|createBelowNormal|createNoWindow,
		uintptr(unsafe.Pointer(&eb[0])), uintptr(unsafe.Pointer(dir16)), uintptr(unsafe.Pointer(&si)), uintptr(unsafe.Pointer(&pi)))
	runtime.KeepAlive(jobs)
	runtime.KeepAlive(inherit)
	runtime.KeepAlive(buf)
	if r == 0 {
		return 0, 0, fmt.Errorf("CreateProcess: %v", e)
	}
	syscall.CloseHandle(pi.Thread)
	return pi.Process, int(pi.ProcessId), nil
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
// when it cannot watch. A parent that started after us (its id was reused) means the real parent is gone.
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
		// The process with our parent's id started after us: a parent is always older than its child, so our real parent
		// is gone and its id was reused (busy machine). Treat it as the calling shell having died (#860: a launcher
		// outlived its killed shell in TestShellKilledAtRandomMoments under load).
		syscall.CloseHandle(h)
		gone()
		return ""
	}
	go func() {
		syscall.WaitForSingleObject(h, syscall.INFINITE)
		gone()
	}()
	return ""
}

// SetUTF8Console switches a real console to UTF-8 output and returns the function that puts the old code page back;
// for a pipe (no console) both do nothing.
func SetUTF8Console() (restore func()) {
	pGetCP := k32.NewProc("GetConsoleOutputCP")
	old, _, _ := pGetCP.Call()
	pSetCP.Call(65001)
	return func() {
		if old != 0 && old != 65001 {
			pSetCP.Call(old)
		}
	}
}
