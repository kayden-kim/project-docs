package label

import "testing"

// A label of at most 5 bytes. It forgets to cut the text, and the table of widths has no entry beyond 5.
func label(text string) string { return text }

var widths [6]int

func FuzzPasses(f *testing.F) {
	f.Add("ab")
	f.Fuzz(func(t *testing.T, text string) {
		if len(label(text)) > len(text) {
			t.Fatalf("label %q is longer than its text", label(text))
		}
	})
}

func FuzzViolated(f *testing.F) {
	f.Add("ab")
	f.Fuzz(func(t *testing.T, text string) {
		if got := label(text); len(got) > 5 {
			t.Fatalf("label %q is longer than 5", got)
		}
	})
}

func FuzzCrashes(f *testing.F) {
	f.Add("ab")
	f.Fuzz(func(t *testing.T, text string) { widths[len(label(text))]++ })
}
