// Stands for Docker Desktop's client: it answers only what NB-442 asks and keeps its names in a text file. No image is really loaded.
using System; using System.IO; using System.Linq;
class Engine { static int Main(string[] a) {
  string s = Environment.GetEnvironmentVariable("STUB_STATE"), rev = Environment.GetEnvironmentVariable("PRODUCT");
  if (a.Length < 2 || a[0] != "--host=npipe:////./pipe/dockerDesktopLinuxEngine") return 90;
  string c = string.Join(" ", a.Skip(1)); var rows = File.ReadAllLines(s).Where(x => x != "").ToList();
  if (c == "info --format {{.OSType}}") { Console.WriteLine("linux"); return 0; }
  if (c == "system df --format json") { Console.WriteLine("{}"); return 0; }
  if (c == "image ls --no-trunc --format {{.Repository}}:{{.Tag}} {{.ID}}") { foreach (var r in rows) Console.WriteLine(r); return 0; }
  if (c.StartsWith("image inspect ")) { var r = rows.FirstOrDefault(x => x.StartsWith(a[3] + " ")); if (r == null) return 1;
    Console.WriteLine("[{\"Id\":\"" + r.Split(' ')[1] + "\",\"Os\":\"linux\",\"Architecture\":\"amd64\",\"Config\":{\"Labels\":{\"org.opencontainers.image.revision\":\"" + rev + "\"}}}]"); return 0; }
  if (c.StartsWith("image load -i ") && File.Exists(a[4])) { File.AppendAllText(s, "localhost/sv-workload-candidate:" + rev + " " + Environment.GetEnvironmentVariable("STUB_ID") + "\n"); return 0; }
  return 91; } }
