using System;
using System.IO;
using System.Diagnostics;
using System.Windows.Forms;
using System.Reflection;

[assembly: AssemblyTitle("我的图库")]
[assembly: AssemblyVersion("0.2.0.0")]
class Moments {
    [STAThread]
    static int Main(string[] args) {
        try {
            string dir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "_internal");
            bool check = args.Length == 1 && args[0] == "--self-test";
            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = Path.Combine(dir, "pythonw.exe");
            info.Arguments = "-I -B \"" + Path.Combine(dir, "main.py") + "\"" + (check ? " --self-test" : "");
            info.UseShellExecute = false;
            info.WorkingDirectory = check ? Environment.CurrentDirectory : dir;
            using (Process child = Process.Start(info)) {
                child.WaitForExit();
                if (child.ExitCode != 0 && !check)
                    MessageBox.Show("程序退出异常，请检查程序目录是否完整。", "我的图库");
                return child.ExitCode;
            }
        } catch (Exception e) {
            MessageBox.Show("请保留程序旁的 _internal 文件夹。\n" + e.Message,"我的图库");
            return 1;
        }
    }
}
