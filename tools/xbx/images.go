package main

import (
	"time"
)

// imageEntry is one row of the agent folder's xbx_images.json (crc32 -> tag of an image this tool
// once promoted to dev.xbe). Nothing writes it since the deploy command was removed (#733); gc
// still reads it to keep the tags of the images it finds.
type imageEntry struct {
	Tag string `json:"tag"`
	At  string `json:"at"`
}

func crcKey(crc uint32) string { return xsp("%08x", crc) }

func nowStamp() string { return time.Now().UTC().Format(time.RFC3339) }
