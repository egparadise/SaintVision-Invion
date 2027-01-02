// Stands for Docker Desktop's client: it answers only what NB-445 asks.
using System; using System.Linq;
class Engine { static int Main(string[] a) {
  if (a.Length < 2 || a[0] != "--host=npipe:////./pipe/dockerDesktopLinuxEngine") return 90;
  string c = string.Join(" ", a.Skip(1)), rev = Environment.GetEnvironmentVariable("PRODUCT"); string[] s = Environment.GetEnvironmentVariable("STUB_FIVE").Split(' ');
  if (c == "info --format {{json .DriverStatus}}") { Console.WriteLine(s[0] == "containerd" ? "[[\"driver-type\",\"io.containerd.snapshotter.v1\"]]" : "[[\"Backing Filesystem\",\"extfs\"]]"); return 0; }
  if (c == "image inspect --format {{.Id}} localhost/sv-node-candidate:" + rev) { Console.WriteLine(s[1]); return 0; }
  if (c == "image inspect --format {{.Id}} localhost/sv-workload-candidate:" + rev) { if (s[2] == "-") return 1; Console.WriteLine(s[2]); return 0; }
  return 91; } }
