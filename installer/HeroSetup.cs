using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Hero Setup")]
[assembly: AssemblyProduct("HERO Desktop AI Assistant")]
[assembly: AssemblyVersion("1.1.0.0")]

namespace HeroInstaller
{
    public class SetupForm : Form
    {
        private Panel pageTerms;
        private Panel pageOptions;
        private Panel pageDone;

        private CheckBox chkAgree;
        private CheckBox chkShortcut;
        private CheckBox chkLaunch;
        private Button btnBack;
        private Button btnNext;
        private Label lblStatus;
        private int step = 0;

        private readonly string appDir;

        public SetupForm()
        {
            string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            // If HeroSetup.exe lives inside <repo>\exes\, install target is parent folder <repo>
            DirectoryInfo di = new DirectoryInfo(exeDir);
            if (di.Name.Equals("exes", StringComparison.OrdinalIgnoreCase) && di.Parent != null)
                appDir = di.Parent.FullName;
            else
                appDir = exeDir;

            Text = "HERO Setup Wizard v1.1";
            Size = new Size(580, 490);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(11, 16, 30);
            ForeColor = Color.FromArgb(230, 238, 255);
            Font = new Font("Segoe UI", 9.5f);

            string icoPath = Path.Combine(appDir, "assets", "hero_icon.ico");
            if (File.Exists(icoPath))
            {
                try { Icon = new Icon(icoPath); } catch { }
            }

            BuildHeader();
            BuildTermsPage();
            BuildOptionsPage();
            BuildDonePage();
            BuildFooter();
            ShowStep(0);
        }

        private void BuildHeader()
        {
            var header = new Panel
            {
                Dock = DockStyle.Top,
                Height = 68,
                BackColor = Color.FromArgb(16, 24, 46)
            };
            var title = new Label
            {
                Text = "HERO SETUP",
                Font = new Font("Agency FB", 22f, FontStyle.Bold),
                ForeColor = Color.FromArgb(56, 189, 248),
                AutoSize = true,
                Location = new Point(20, 10)
            };
            var sub = new Label
            {
                Text = "AI Desktop Assistant v1.1 · Local Application Installer",
                Font = new Font("Segoe UI", 9f),
                ForeColor = Color.FromArgb(148, 163, 204),
                AutoSize = true,
                Location = new Point(22, 44)
            };
            header.Controls.Add(title);
            header.Controls.Add(sub);
            Controls.Add(header);
        }

        private void BuildTermsPage()
        {
            pageTerms = new Panel { Location = new Point(20, 82), Size = new Size(524, 310), BackColor = BackColor };
            var lbl = new Label
            {
                Text = "1. Terms, Conditions & What's New (v1.1)",
                Font = new Font("Segoe UI", 11.5f, FontStyle.Bold),
                ForeColor = Color.FromArgb(125, 207, 255),
                AutoSize = true,
                Location = new Point(0, 0)
            };
            var box = new TextBox
            {
                Multiline = true,
                ReadOnly = true,
                ScrollBars = ScrollBars.Vertical,
                Location = new Point(0, 30),
                Size = new Size(524, 236),
                BackColor = Color.FromArgb(17, 23, 40),
                ForeColor = Color.FromArgb(215, 224, 248),
                BorderStyle = BorderStyle.FixedSingle,
                Font = new Font("Segoe UI", 9f),
                Text =
                    "HERO Desktop AI Assistant v1.1 — Included Features\r\n" +
                    "------------------------------------------------------------\r\n" +
                    "• Universal UIA-First + Windows 11 Built-in OCR + AI Vision\r\n" +
                    "• Multiclick Loop with cyan coordinate grid & 3× retry verify\r\n" +
                    "• Paint Mode & Paint Draw (shapes, logos, image trace, layers)\r\n" +
                    "• Shorts / Reels Mode (accurate timer, Win32 scroll, ad-skip)\r\n" +
                    "• Live Macro Recorder (records & replays clicks + drags)\r\n" +
                    "• Open-in-Terminal / VS Code / Antigravity / Cursor commands\r\n" +
                    "• Animated H logo, sci-fi UI, gradient & Dynamic Island colors\r\n" +
                    "• Voice 1.5s auto-stop & offline guide (hero_guide.html)\r\n\r\n" +
                    "Terms and Conditions\r\n" +
                    "------------------------------------------------------------\r\n\r\n" +
                    "1. Use at Your Own Discretion\r\n" +
                    "   Hero automates mouse, keyboard, file, browser, and Paint actions\r\n" +
                    "   on your computer based on your typed or spoken commands.\r\n\r\n" +
                    "2. Privacy & API Keys\r\n" +
                    "   Your API keys (Gemini / Groq) and memories are stored locally on\r\n" +
                    "   your computer inside config.json and ~/.hero/. Never share your\r\n" +
                    "   config.json file publicly.\r\n\r\n" +
                    "3. Screen Captures & Voice\r\n" +
                    "   Vision commands and Shorts Mode capture temporary screenshots\r\n" +
                    "   strictly to perform your requests. Shorts screenshots auto-delete\r\n" +
                    "   after 7 days.\r\n\r\n" +
                    "4. No Warranty\r\n" +
                    "   This software is provided 'as is' without warranty of any kind.\r\n" +
                    "   You are responsible for reviewing automated actions on your PC.\r\n\r\n" +
                    "Click 'I agree' below to continue installing Hero."
            };
            chkAgree = new CheckBox
            {
                Text = "I have read and agree to the Terms and Conditions",
                AutoSize = true,
                Location = new Point(2, 278),
                ForeColor = Color.FromArgb(230, 238, 255)
            };
            chkAgree.CheckedChanged += (s, e) => UpdateButtons();

            pageTerms.Controls.Add(lbl);
            pageTerms.Controls.Add(box);
            pageTerms.Controls.Add(chkAgree);
            Controls.Add(pageTerms);
        }

        private void BuildOptionsPage()
        {
            pageOptions = new Panel { Location = new Point(20, 82), Size = new Size(524, 310), BackColor = BackColor, Visible = false };
            var lbl = new Label
            {
                Text = "2. Finish Install Options",
                Font = new Font("Segoe UI", 11.5f, FontStyle.Bold),
                ForeColor = Color.FromArgb(125, 207, 255),
                AutoSize = true,
                Location = new Point(0, 0)
            };
            var pathLbl = new Label
            {
                Text = "Application folder:\n" + appDir,
                AutoSize = false,
                Size = new Size(500, 48),
                Location = new Point(0, 36),
                ForeColor = Color.FromArgb(175, 190, 224)
            };
            chkShortcut = new CheckBox
            {
                Text = "Add Hero shortcut to Desktop / Homescreen (Hero.lnk)",
                Checked = true,
                AutoSize = true,
                Location = new Point(4, 102),
                ForeColor = Color.FromArgb(230, 238, 255)
            };
            chkLaunch = new CheckBox
            {
                Text = "Launch Hero when installation finishes",
                Checked = true,
                AutoSize = true,
                Location = new Point(4, 134),
                ForeColor = Color.FromArgb(230, 238, 255)
            };
            var note = new Label
            {
                Text = "Tip: On first launch, Hero.bat automatically sets up Python .venv\nand installs any missing packages.",
                AutoSize = false,
                Size = new Size(500, 52),
                Location = new Point(4, 180),
                ForeColor = Color.FromArgb(148, 163, 204)
            };

            pageOptions.Controls.Add(lbl);
            pageOptions.Controls.Add(pathLbl);
            pageOptions.Controls.Add(chkShortcut);
            pageOptions.Controls.Add(chkLaunch);
            pageOptions.Controls.Add(note);
            Controls.Add(pageOptions);
        }

        private void BuildDonePage()
        {
            pageDone = new Panel { Location = new Point(20, 82), Size = new Size(524, 310), BackColor = BackColor, Visible = false };
            var lbl = new Label
            {
                Text = "✓  Hero Installation Complete",
                Font = new Font("Segoe UI", 14f, FontStyle.Bold),
                ForeColor = Color.FromArgb(158, 206, 106),
                AutoSize = true,
                Location = new Point(0, 20)
            };
            lblStatus = new Label
            {
                Text = "",
                AutoSize = false,
                Size = new Size(500, 150),
                Location = new Point(2, 66),
                ForeColor = Color.FromArgb(215, 224, 248)
            };
            pageDone.Controls.Add(lbl);
            pageDone.Controls.Add(lblStatus);
            Controls.Add(pageDone);
        }

        private void BuildFooter()
        {
            var footer = new Panel
            {
                Dock = DockStyle.Bottom,
                Height = 56,
                BackColor = Color.FromArgb(16, 24, 46)
            };
            btnBack = new Button
            {
                Text = "< Back",
                Size = new Size(92, 32),
                Location = new Point(340, 12),
                BackColor = Color.FromArgb(30, 41, 68),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat
            };
            btnBack.FlatAppearance.BorderColor = Color.FromArgb(70, 95, 145);
            btnBack.Click += (s, e) => ShowStep(Math.Max(0, step - 1));

            btnNext = new Button
            {
                Text = "Next >",
                Size = new Size(116, 32),
                Location = new Point(442, 12),
                BackColor = Color.FromArgb(56, 139, 253),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold)
            };
            btnNext.FlatAppearance.BorderSize = 0;
            btnNext.Click += OnNextClicked;

            footer.Controls.Add(btnBack);
            footer.Controls.Add(btnNext);
            Controls.Add(footer);
        }

        private void ShowStep(int idx)
        {
            step = idx;
            pageTerms.Visible = (step == 0);
            pageOptions.Visible = (step == 1);
            pageDone.Visible = (step == 2);
            UpdateButtons();
        }

        private void UpdateButtons()
        {
            btnBack.Visible = (step == 1);
            if (step == 0)
            {
                btnNext.Text = "Next >";
                btnNext.Enabled = chkAgree.Checked;
            }
            else if (step == 1)
            {
                btnNext.Text = "Finish Install";
                btnNext.Enabled = true;
            }
            else
            {
                btnNext.Text = "Close";
                btnNext.Enabled = true;
            }
        }

        private void OnNextClicked(object sender, EventArgs e)
        {
            if (step == 0)
            {
                if (!chkAgree.Checked) return;
                ShowStep(1);
            }
            else if (step == 1)
            {
                RunInstall();
                ShowStep(2);
            }
            else
            {
                Close();
            }
        }

        private void RunInstall()
        {
            string summary = "";
            string cfgPath = Path.Combine(appDir, "config.json");
            string examplePath = Path.Combine(appDir, "config.example.json");
            if (!File.Exists(cfgPath) && File.Exists(examplePath))
            {
                File.Copy(examplePath, cfgPath, false);
                summary += "• Created default config.json\n";
            }
            else
            {
                summary += "• Config ready (existing config.json preserved)\n";
            }

            if (chkShortcut.Checked)
            {
                try
                {
                    string bat = Path.Combine(appDir, "Hero.bat");
                    string ico = Path.Combine(appDir, "assets", "hero_icon.ico");
                    string desktop = Environment.GetFolderPath(Environment.SpecialFolder.Desktop);
                    string lnk = Path.Combine(desktop, "Hero.lnk");
                    string ps =
                        "$ws=New-Object -ComObject WScript.Shell;" +
                        "$s=$ws.CreateShortcut('" + lnk.Replace("'", "''") + "');" +
                        "$s.TargetPath='" + bat.Replace("'", "''") + "';" +
                        "$s.WorkingDirectory='" + appDir.Replace("'", "''") + "';" +
                        (File.Exists(ico) ? "$s.IconLocation='" + ico.Replace("'", "''") + ",0';" : "") +
                        "$s.Description='Launch / Toggle Hero AI Desktop Assistant';" +
                        "$s.Save();";
                    Process.Start(new ProcessStartInfo
                    {
                        FileName = "powershell.exe",
                        Arguments = "-NoProfile -ExecutionPolicy Bypass -Command \"" + ps + "\"",
                        CreateNoWindow = true,
                        UseShellExecute = false
                    }).WaitForExit(5000);
                    summary += "• Added Hero shortcut to Desktop:\n  " + lnk + "\n";
                }
                catch (Exception ex)
                {
                    summary += "• Shortcut creation failed: " + ex.Message + "\n";
                }
            }
            else
            {
                summary += "• Skipped Desktop shortcut\n";
            }

            if (chkLaunch.Checked)
            {
                string bat = Path.Combine(appDir, "Hero.bat");
                if (File.Exists(bat))
                {
                    Process.Start(new ProcessStartInfo
                    {
                        FileName = bat,
                        WorkingDirectory = appDir,
                        UseShellExecute = true
                    });
                    summary += "• Launched Hero.bat\n";
                }
            }

            summary += "\n• Offline guide: hero_guide.html (or click '?' inside Hero)\nPress Ctrl + Space anytime to summon Hero!";
            lblStatus.Text = summary;
        }

        [STAThread]
        public static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm());
        }
    }
}
