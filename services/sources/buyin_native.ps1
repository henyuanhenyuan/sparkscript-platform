param([string]$Payload)

# Windows PowerShell 5.1. This bridge only attaches to an existing normal browser.
# It never opens a browser, switches accounts, exports credentials, or uses a clipboard.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$InformationPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$script:Deadline = [DateTime]::UtcNow.AddSeconds(15)
$script:TargetHandle = [IntPtr]::Zero
$script:TargetPid = 0
$script:WriteStarted = $false

function Stop-Bridge([string]$Code, [string]$Message) {
    $problem = New-Object System.InvalidOperationException($Message)
    $problem.Data['bridgeCode'] = $Code
    throw $problem
}

function Assert-TimeBudget {
    if ([DateTime]::UtcNow -gt $script:Deadline) {
        Stop-Bridge 'timeout' '百应界面读取超时，请待原窗口加载完成后重试。'
    }
}

function Initialize-Bridge {
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
public static class BuyinNativeDesktop {
    private delegate bool WindowCallback(IntPtr window, IntPtr data);
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
    [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] private static extern IntPtr GetThreadDesktop(uint threadId);
    [DllImport("user32.dll", SetLastError=true)] private static extern bool EnumDesktopWindows(IntPtr desktop, WindowCallback callback, IntPtr data);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr window);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] private static extern bool AttachThreadInput(uint attach, uint attachTo, bool on);
    [DllImport("user32.dll")] private static extern bool BringWindowToTop(IntPtr window);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr window, out int processId);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder name, int size);
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT point);
    [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr window, uint flags);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out POINT point);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint x, uint y, uint data, UIntPtr extraInfo);
    public static int Owner(IntPtr window) { int owner; GetWindowThreadProcessId(window, out owner); return owner; }
    public static string ClassName(IntPtr window) {
        var name = new StringBuilder(128); GetClassName(window, name, name.Capacity); return name.ToString();
    }
    public static bool ClickAtVerifiedPoint(IntPtr window, int x, int y) {
        POINT cursor;
        if (!GetCursorPos(out cursor) || cursor.X != x || cursor.Y != y || GetForegroundWindow() != window ||
            GetAncestor(WindowFromPoint(cursor), 2) != window) return false;
        mouse_event(2, 0, 0, 0, UIntPtr.Zero);
        mouse_event(4, 0, 0, 0, UIntPtr.Zero);
        return true;
    }
    public static bool FocusWindow(IntPtr window) {
        if (IsIconic(window)) {
            ShowWindowAsync(window, 9);
            System.Threading.Thread.Sleep(250);
        }
        if (GetForegroundWindow() == window) return !IsIconic(window);
        IntPtr foreground = GetForegroundWindow();
        int foregroundPid;
        int targetPid;
        uint foregroundThread = GetWindowThreadProcessId(foreground, out foregroundPid);
        uint targetThread = GetWindowThreadProcessId(window, out targetPid);
        uint self = GetCurrentThreadId();
        bool attachedForeground = foregroundThread != 0 && foregroundThread != self &&
            AttachThreadInput(self, foregroundThread, true);
        bool attachedTarget = targetThread != 0 && targetThread != self &&
            AttachThreadInput(self, targetThread, true);
        BringWindowToTop(window);
        SetForegroundWindow(window);
        if (attachedTarget) AttachThreadInput(self, targetThread, false);
        if (attachedForeground) AttachThreadInput(self, foregroundThread, false);
        return GetForegroundWindow() == window && !IsIconic(window);
    }
    public static IntPtr[] Windows() {
        var windows = new List<IntPtr>();
        var desktop = GetThreadDesktop(GetCurrentThreadId());
        if (desktop == IntPtr.Zero || !EnumDesktopWindows(desktop, (window, data) => {
            if (IsWindowVisible(window) && ClassName(window) == "Chrome_WidgetWin_1") windows.Add(window);
            return true;
        }, IntPtr.Zero)) throw new Win32Exception(Marshal.GetLastWin32Error());
        return windows.ToArray();
    }
}
'@
    $script:Walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $script:Any = [System.Windows.Automation.Condition]::TrueCondition
    $script:SessionId = (Get-Process -Id $PID).SessionId
}

function Get-Nodes($Element) {
    Assert-TimeBudget
    @($Element.FindAll([System.Windows.Automation.TreeScope]::Descendants, $script:Any))
}

function Get-Kids($Element) {
    @($Element.FindAll([System.Windows.Automation.TreeScope]::Children, $script:Any))
}

function Test-Shown($Element) {
    try { return (!$Element.Current.IsOffscreen -and !$Element.Current.BoundingRectangle.IsEmpty) } catch { return $false }
}

function Get-Label($Element) {
    # A page can re-render while the tree is being walked; a stale node must
    # be skipped, not abort the whole board read.
    try { return ([string]$Element.Current.Name).Trim() } catch { return '' }
}

function Test-Descendant($Element, $Ancestor) {
    $cursor = $Element
    for ($depth = 0; $depth -lt 80 -and $null -ne $cursor; $depth++) {
        if ([System.Windows.Automation.Automation]::Compare($cursor, $Ancestor)) { return $true }
        $cursor = $script:Walker.GetParent($cursor)
    }
    return $false
}

function Get-OfficialUri([string]$Value) {
    $uri = $null
    if (!$Value -or $Value -notmatch '^https://buyin\.jinritemai\.com(?:[/?#]|$)' -or
        ![Uri]::TryCreate($Value, [UriKind]::Absolute, [ref]$uri)) { return $null }
    if ($uri.Scheme -ne 'https' -or $uri.DnsSafeHost -ne 'buyin.jinritemai.com' -or
        $uri.UserInfo -or !$uri.IsDefaultPort) { return $null }
    return $uri
}

function Assert-Window([IntPtr]$Handle, [int]$BrowserPid) {
    Assert-TimeBudget
    if ($Handle -eq [IntPtr]::Zero -or ![BuyinNativeDesktop]::IsWindow($Handle) -or
        [BuyinNativeDesktop]::Owner($Handle) -ne $BrowserPid) {
        Stop-Bridge 'window_closed' '原百应窗口已关闭或窗口归属发生变化，请重新选择仍打开的原窗口。'
    }
    $browser = Get-Process -Id $BrowserPid -ErrorAction SilentlyContinue
    if (!$browser -or $browser.ProcessName -notin @('msedge', 'chrome') -or $browser.SessionId -ne $script:SessionId -or
        [BuyinNativeDesktop]::ClassName($Handle) -ne 'Chrome_WidgetWin_1' -or
        ![BuyinNativeDesktop]::IsWindowVisible($Handle) -or $Handle -notin @([BuyinNativeDesktop]::Windows())) {
        Stop-Bridge 'wrong_window' '目标不是当前桌面上可见的正常 Edge 或 Chrome 窗口。'
    }
}

function Restore-ExplicitWindow([IntPtr]$Handle, [int]$BrowserPid) {
    # Called only for an explicit navigate/capture, never for find/inspect. Restoring
    # the verified original HWND lets Chromium expose its existing page to UIA again.
    Assert-Window $Handle $BrowserPid
    if (![BuyinNativeDesktop]::IsIconic($Handle)) { return }
    [void][BuyinNativeDesktop]::ShowWindowAsync($Handle, 9)
    $documentCondition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        Start-Sleep -Milliseconds 100
        Assert-Window $Handle $BrowserPid
        if ([BuyinNativeDesktop]::IsIconic($Handle)) { continue }
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($Handle)
        $documents = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $documentCondition) | Where-Object { Test-Shown $_ })
        if ($documents.Count) { return }
    }
    if ([BuyinNativeDesktop]::IsIconic($Handle)) { Stop-Bridge 'window_hidden' '未能恢复原百应窗口，请手动恢复该窗口后重试。' }
    Stop-Bridge 'page_unavailable' '原百应窗口已恢复，但可见文档尚未就绪，请加载完成后重试。'
}

function Get-Context([IntPtr]$Handle, [int]$BrowserPid) {
    Assert-Window $Handle $BrowserPid
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($Handle)
    if ($root.Current.ProcessId -ne $BrowserPid) { Stop-Bridge 'window_closed' '原百应窗口的进程归属发生变化。' }
    $editCondition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
    $addresses = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $editCondition) | Where-Object {
        (Test-Shown $_) -and $_.Current.ProcessId -eq $BrowserPid -and
        ($_.Current.ClassName -eq 'OmniboxViewViews' -or
            $_.Current.Name -match '^(地址和搜索栏|地址与搜索栏|地址栏和搜索栏|地址栏|Address and search bar|Address bar|Search or enter web address)$')
    })
    # A page may imitate an address-bar label; only browser chrome outside a Document qualifies.
    $addresses = @($addresses | Where-Object {
        $cursor = $script:Walker.GetParent($_)
        $insideDocument = $false
        for ($depth = 0; $depth -lt 50 -and $cursor; $depth++) {
            if ($cursor.Current.ControlType -eq [System.Windows.Automation.ControlType]::Document) { $insideDocument = $true; break }
            if ([System.Windows.Automation.Automation]::Compare($cursor, $root)) { break }
            $cursor = $script:Walker.GetParent($cursor)
        }
        !$insideDocument
    })
    if ($addresses.Count -lt 1) { Stop-Bridge 'address_unavailable' '无法只读确认原窗口的原生地址栏，请保持浏览器地址栏可见。' }
    $valuePattern = $null
    if (!$addresses[0].TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$valuePattern)) {
        Stop-Bridge 'address_unavailable' '原浏览器地址栏未提供可验证的原生地址。'
    }
    $uri = Get-OfficialUri $valuePattern.Current.Value
    if (!$uri) { Stop-Bridge 'wrong_page' '原窗口的活动标签不是无端口、无凭据的百应官方 HTTPS 页面。' }
    $documentCondition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
    $documents = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $documentCondition) | Where-Object {
        if (!(Test-Shown $_)) { return $false }
        $documentValue = $null
        if (!$_.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$documentValue)) { return $false }
        $documentUri = Get-OfficialUri $documentValue.Current.Value
        return ($null -ne $documentUri -and $documentUri.AbsoluteUri -ceq $uri.AbsoluteUri)
    })
    if ($documents.Count -lt 1) { Stop-Bridge 'page_unavailable' '原生地址栏与可见百应文档尚未一致，请等待页面加载完成。' }
    $document = $documents[0]
    $nodes = @(Get-Nodes $document)
    $expired = $false
    $landmarks = @{}
    $workspaceNames = @('经营数据','达人首页','达人工作台','机构工作台','商家工作台','佣金收入','带货数据','我的橱窗','选品广场','联盟榜单','数据中心','电商罗盘','商品管理','带货内容','本品结算金额')
    $menuNames = @('首页','选品','数据','合作','商品','直播','佣金','经营数据','选品广场','联盟榜单','数据中心','我的合作','订单管理','带货数据')
    $workspace = $false
    foreach ($node in $nodes) {
        Assert-TimeBudget
        if (!(Test-Shown $node)) { continue }
        $name = Get-Label $node
        if ($name -in $workspaceNames) { $workspace = $true }
        if ($name -in $menuNames) { $landmarks[$name] = $true }
        if ($name -in @('用户未登录', '请重新登录')) {
            $inTable = $false
            $cursor = $node
            for ($depth = 0; $depth -lt 60 -and $cursor; $depth++) {
                if ($cursor.Current.ControlType -in @([System.Windows.Automation.ControlType]::Table,
                    [System.Windows.Automation.ControlType]::DataGrid, [System.Windows.Automation.ControlType]::DataItem)) { $inTable = $true; break }
                if ([System.Windows.Automation.Automation]::Compare($cursor, $document)) { break }
                $cursor = $script:Walker.GetParent($cursor)
            }
            if (!$inTable) { $expired = $true }
        }
    }
    $loginRoute = $uri.AbsolutePath -match '(?i)(?:^|/)(?:login|signin|sign-in|role|roles|role-select|role-selection|select-role|choose-role)(?:/|$)'
    # Accept any official Buyin page that is not a login/role route. Requiring a
    # dashboard path or specific menu labels misses valid product/report pages.
    $loggedIn = !$expired -and !$loginRoute
    return [pscustomobject]@{ Handle=$Handle; BrowserPid=$BrowserPid; Root=$root; Address=$addresses[0]; Uri=$uri;
        Document=$document; Nodes=$nodes; LoggedIn=[bool]$loggedIn; LoginExpired=[bool]($expired -or $loginRoute) }
}

function Get-PublicWindow($Context) {
    return [ordered]@{ handle=$Context.Handle.ToInt64(); pid=$Context.BrowserPid; url=$Context.Uri.AbsoluteUri; loggedIn=[bool]$Context.LoggedIn }
}

function Test-BuyinTitle([string]$Value) {
    return $Value -match '百应|巨量|jinritemai|buyin'
}

function Select-TabItem($Tab) {
    $pattern = $null
    if ($Tab.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        try { $pattern.Select(); return $true } catch { }
    }
    $invoke = $null
    if ($Tab.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$invoke)) {
        try { $invoke.Invoke(); return $true } catch { }
    }
    return $false
}

function Find-BuyinTabContext([IntPtr]$Handle, [int]$BrowserPid) {
    Assert-TimeBudget
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($Handle)
    if ($root.Current.ProcessId -ne $BrowserPid) { return $null }
    $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::TabItem)
    $tabs = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition))
    if (!$tabs.Count) { return $null }
    $active = @($tabs | Where-Object {
        try { [bool]$_.GetCurrentPropertyValue([System.Windows.Automation.SelectionItemPattern]::IsSelectedProperty) } catch { $false }
    } | Select-Object -First 1)
    if ([BuyinNativeDesktop]::IsIconic($Handle)) {
        [void][BuyinNativeDesktop]::ShowWindowAsync($Handle, 9)
        Start-Sleep -Milliseconds 400
    }
    foreach ($tab in $tabs) {
        Assert-TimeBudget
        $selected = try { [bool]$tab.GetCurrentPropertyValue([System.Windows.Automation.SelectionItemPattern]::IsSelectedProperty) } catch { $false }
        if ($selected) { continue }
        $name = try { [string]$tab.Current.Name } catch { '' }
        if ($name -match '^(新标签页|新建标签页|about:?)') { continue }
        if (!(Select-TabItem $tab)) { continue }
        [void][BuyinNativeDesktop]::SetForegroundWindow($Handle)
        Start-Sleep -Milliseconds 450
        try { return Get-Context $Handle $BrowserPid } catch {
            if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
            try { Start-Sleep -Milliseconds 400; return Get-Context $Handle $BrowserPid } catch {
                if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
            }
        }
    }
    if ($active.Count) {
        [void](Select-TabItem $active[0])
        Start-Sleep -Milliseconds 200
    }
    return $null
}

function Open-ReportTab([IntPtr]$Handle, [int]$BrowserPid, [string]$PromotionId) {
    # No official tab is open (for example the user closed it). Open the
    # verified product page in a new tab of the same logged-in browser instead
    # of launching a separate Playwright browser.
    Assert-Window $Handle $BrowserPid
    if ([BuyinNativeDesktop]::IsIconic($Handle)) {
        [void][BuyinNativeDesktop]::ShowWindowAsync($Handle, 9)
        Start-Sleep -Milliseconds 300
    }
    [void][BuyinNativeDesktop]::SetForegroundWindow($Handle)
    Assert-Foreground
    # Ctrl+T / Ctrl+L keep every existing tab intact; typing only the already
    # validated official URL avoids touching page content or credentials.
    [System.Windows.Forms.SendKeys]::SendWait('^t')
    Start-Sleep -Milliseconds 500
    Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait('^l')
    Start-Sleep -Milliseconds 200
    $destination = 'https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=' + $PromotionId
    [System.Windows.Forms.SendKeys]::SendWait($destination)
    Start-Sleep -Milliseconds 200
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    for ($attempt = 0; $attempt -lt 35; $attempt++) {
        Start-Sleep -Milliseconds 200
        Assert-Foreground
        try { return Get-Context $Handle $BrowserPid } catch {
            if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
        }
        $context = Find-BuyinTabContext $Handle $BrowserPid
        if ($context) { return $context }
    }
    Stop-Bridge 'page_unavailable' '未能在原浏览器中打开本商品百应页，请手动打开后重试。'
}

function Normalize-Text([string]$Value) {
    return (($Value -replace '[\s\p{P}\p{S}]', '')).ToLowerInvariant()
}

function Find-ProductSearchBox([IntPtr]$Handle, [int]$BrowserPid) {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($Handle)
    $boxes = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::ComboBox))))
    $best = $null
    $bestScore = -1
    foreach ($box in $boxes) {
        if ($box.Current.ClassName -notmatch 'aurora-input') { continue }
        $rect = $box.Current.BoundingRectangle
        if ($rect.Width -le 0) { continue }
        $score = [int]$rect.X
        $label = [string]$box.Current.Name
        if ($label -match '搜索|商品') { $score += 100000 }
        if ($score -gt $bestScore) { $best = $box; $bestScore = $score }
    }
    if ($best) { return $best }
    # Fallback: the search field sits in the header's right side.
    $rect = $root.Current.BoundingRectangle
    for ($y = 220; $y -le 380; $y += 10) {
        for ($x = [int]($rect.Right - 520); $x -le [int]($rect.Right - 80); $x += 20) {
            $point = New-Object System.Windows.Point($x, [int]($rect.Top + $y))
            $element = [System.Windows.Automation.AutomationElement]::FromPoint($point)
            if (!$element) { continue }
            if ($element.Current.ControlType -eq [System.Windows.Automation.ControlType]::ComboBox -and
                $element.Current.ClassName -match 'aurora-input') {
                $value = $null
                if ($element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$value)) {
                    return $element
                }
            }
        }
    }
    return $null
}

function Find-SelectionTab([IntPtr]$Handle, [int]$BrowserPid) {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($Handle)
    $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::TabItem)
    $tabs = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition))
    foreach ($tab in $tabs) {
        Assert-TimeBudget
        $rect = $tab.Current.BoundingRectangle
        if ($rect.Width -le 0 -or $rect.Y -ge 100) { continue }
        if ($tab.Current.Name -notmatch '选品') { continue }
        if (!(Select-TabItem $tab)) { continue }
        Start-Sleep -Milliseconds 350
        try {
            $context = Get-Context $Handle $BrowserPid
            if ($context.Uri.AbsolutePath -eq '/dashboard/merch-picking-library') { return $context }
        } catch {
            if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
        }
    }
    return $null
}

function Find-ProductDecision([IntPtr]$Handle, [int]$BrowserPid, [string]$Sku, [string]$Name) {
    Assert-Window $Handle $BrowserPid
    # Reuse an already loaded official selection-square tab when present.
    $context = Find-SelectionTab $Handle $BrowserPid
    if (!$context) {
        Assert-Foreground
        $context = Find-SelectionTab $Handle $BrowserPid
    }
    if (!$context) {
        # Open the official selection square in a new tab so existing tabs remain.
        [System.Windows.Forms.SendKeys]::SendWait('^t')
        Start-Sleep -Milliseconds 500
        Assert-Foreground
        [System.Windows.Forms.SendKeys]::SendWait('^l')
        Start-Sleep -Milliseconds 200
        Assert-Foreground
        [System.Windows.Forms.SendKeys]::SendWait('https://buyin.jinritemai.com/dashboard/merch-picking-library')
        Start-Sleep -Milliseconds 200
        Assert-Foreground
        [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
        for ($attempt = 0; $attempt -lt 50; $attempt++) {
            Start-Sleep -Milliseconds 300
            if ([BuyinNativeDesktop]::IsIconic($Handle)) {
                [void][BuyinNativeDesktop]::ShowWindowAsync($Handle, 9)
                Start-Sleep -Milliseconds 250
            }
            try {
                $current = Get-Context $Handle $BrowserPid
                if ($current.Uri.AbsolutePath -eq '/dashboard/merch-picking-library') { $context = $current; break }
            } catch {
                if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
            }
            $context = Find-SelectionTab $Handle $BrowserPid
            if ($context) { break }
        }
    }
    if (!$context) { Stop-Bridge 'page_unavailable' '未能打开百应选品广场，请稍后重试。' }
    $box = Find-ProductSearchBox $Handle $BrowserPid
    if (!$box) { Stop-Bridge 'address_unavailable' '未能找到百应选品广场的商品搜索框。' }
    $value = $null
    if (!$box.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$value)) {
        Stop-Bridge 'address_unavailable' '百应商品搜索框不可写入。'
    }
    Start-Interaction
    Assert-Foreground
    $box.SetFocus()
    $value.SetValue($Sku)
    Start-Sleep -Milliseconds 200
    Assert-Foreground
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    $wanted = Normalize-Text $Name
    if ($wanted.Length -gt 12) { $wanted = $wanted.Substring(0, 12) }
    $boxBounds = $box.Current.BoundingRectangle
    $minY = if ($boxBounds.Height -gt 0) { $boxBounds.Y + $boxBounds.Height + 10 } else { 200 }
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($Handle)
    $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Text)
    $match = $null
    $nodes = @()
    for ($attempt = 0; $attempt -lt 16; $attempt++) {
        Assert-TimeBudget
        Start-Sleep -Milliseconds 500
        if ([BuyinNativeDesktop]::IsIconic($Handle)) {
            [void][BuyinNativeDesktop]::ShowWindowAsync($Handle, 9)
            Start-Sleep -Milliseconds 250
        }
        $nodes = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition))
        foreach ($node in $nodes) {
            $bounds = $node.Current.BoundingRectangle
            if ($bounds.Width -le 0 -or $bounds.Y -lt $minY) { continue }
            $label = Normalize-Text ([string]$node.Current.Name)
            if ($wanted -and $label.Contains($wanted)) { $match = $node; break }
        }
        if ($match) { break }
    }
    if (!$match) { Stop-Bridge 'product_not_found' '选品广场没有返回本商品，请核对商品编号。' }
    $bounds = $match.Current.BoundingRectangle
    Assert-Foreground
    [void][BuyinNativeDesktop]::SetCursorPos([int]($bounds.X + $bounds.Width / 2), [int]($bounds.Y + $bounds.Height / 2))
    Start-Sleep -Milliseconds 150
    Assert-Foreground
    [BuyinNativeDesktop]::ClickAtVerifiedPoint($Handle, [int]($bounds.X + $bounds.Width / 2), [int]($bounds.Y + $bounds.Height / 2)) | Out-Null
    for ($attempt = 0; $attempt -lt 50; $attempt++) {
        Assert-TimeBudget
        Start-Sleep -Milliseconds 300
        if ([BuyinNativeDesktop]::IsIconic($Handle)) {
            [void][BuyinNativeDesktop]::ShowWindowAsync($Handle, 9)
            Start-Sleep -Milliseconds 250
        }
        try {
            $current = Get-Context $Handle $BrowserPid
            if ($current.Uri.AbsolutePath -eq '/dashboard/merch-picking-library/merch-promoting') {
                $ids = @([regex]::Matches($current.Uri.Query, '[?&]id=([0-9]{1,32})(?:&|$)') |
                    ForEach-Object { $_.Groups[1].Value })
                $productIds = @([regex]::Matches($current.Uri.Query, '[?&]product_id=([0-9]{1,32})(?:&|$)') |
                    ForEach-Object { $_.Groups[1].Value })
                if ($ids.Count -eq 1 -and $ids[0] -match '^[0-9]{1,32}$' -and
                    (!$productIds.Count -or $productIds -contains $Sku)) {
                    return [ordered]@{ ok=$true; promotionId=$ids[0]; window=(Get-PublicWindow $current) }
                }
            }
        } catch {
            if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
        }
    }
    Stop-Bridge 'product_not_found' '未能打开本商品的百应决策页，请手动打开后核对。'
}

function Get-ActionContext([IntPtr]$Handle, [int]$BrowserPid, [string]$PromotionId) {
    # The attached window can also host the workbench tab. An explicit read or
    # navigation must switch to an official Buyin tab instead of requiring the
    # user's currently active tab to already be one.
    try { return Get-Context $Handle $BrowserPid } catch {
        if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
    }
    $context = Find-BuyinTabContext $Handle $BrowserPid
    if ($context) { return $context }
    return Open-ReportTab $Handle $BrowserPid $PromotionId
}

function Find-ExistingWindow($Request) {
    $candidates = @()
    foreach ($handle in @([BuyinNativeDesktop]::Windows())) {
        Assert-TimeBudget
        $ownerPid = [BuyinNativeDesktop]::Owner($handle)
        $browser = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
        if (!$browser -or $browser.ProcessName -notin @('msedge','chrome') -or $browser.SessionId -ne $script:SessionId) { continue }
        $title = ''
        try { $title = [string]([System.Windows.Automation.AutomationElement]::FromHandle($handle)).Current.Name } catch { }
        if ((Test-BuyinTitle $title) -and [BuyinNativeDesktop]::IsIconic($handle)) {
            [void][BuyinNativeDesktop]::ShowWindowAsync($handle, 9)
            Start-Sleep -Milliseconds 400
        }
        try {
            # The Buyin page may be a background tab; the active tab only is not enough.
            $context = Get-Context $handle $ownerPid
            if (!($candidates | Where-Object {
                $_.Handle -eq $context.Handle -and $_.Uri.AbsoluteUri -ceq $context.Uri.AbsoluteUri
            })) { $candidates += $context }
            if ($context.LoggedIn) { continue }
        } catch {
            if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
        }
        try {
            $context = Find-BuyinTabContext $handle $ownerPid
            if ($context -and !($candidates | Where-Object {
                $_.Handle -eq $context.Handle -and $_.Uri.AbsoluteUri -ceq $context.Uri.AbsoluteUri
            })) { $candidates += $context }
        } catch {
            if ($_.Exception.Data['bridgeCode'] -eq 'timeout') { throw }
            # Ignore unrelated tabs/windows without disclosing their URLs or contents.
        }
    }
    if (!$candidates.Count) { return [ordered]@{ ok=$true; window=$null } }
    if ($Request.handle) {
        $preferred = @($candidates | Where-Object {
            $_.Handle.ToInt64() -eq [long]$Request.handle -and (!$Request.pid -or $_.BrowserPid -eq [int]$Request.pid)
        })
        if ($preferred.Count -eq 1) { return [ordered]@{ ok=$true; window=(Get-PublicWindow $preferred[0]) } }
    }
    $foreground = @($candidates | Where-Object { $_.Handle -eq [BuyinNativeDesktop]::GetForegroundWindow() })
    if ($foreground.Count -eq 1) { return [ordered]@{ ok=$true; window=(Get-PublicWindow $foreground[0]) } }
    $logged = @($candidates | Where-Object { $_.LoggedIn })
    if ($logged.Count -eq 1) { return [ordered]@{ ok=$true; window=(Get-PublicWindow $logged[0]) } }
    if ($logged.Count -gt 1) { Stop-Bridge 'ambiguous_window' '发现多个已登录的百应窗口，请将要接入的原窗口置于前台后重试。' }
    return [ordered]@{ ok=$true; window=(Get-PublicWindow $candidates[0]) }
}

function Assert-Foreground {
    Assert-Window $script:TargetHandle $script:TargetPid
    if (![BuyinNativeDesktop]::IsIconic($script:TargetHandle) -and
        [BuyinNativeDesktop]::GetForegroundWindow() -eq $script:TargetHandle) { return }
    # A read usually starts from the workbench tab, so the official window is not
    # foreground. Attach to the current foreground thread and activate only the
    # already verified window instead of aborting the whole read.
    if (![BuyinNativeDesktop]::FocusWindow($script:TargetHandle)) {
        Stop-Bridge 'focus_changed' '无法将原百应窗口切到前台，请手动切回原窗口后重试。'
    }
}

function Start-Interaction {
    if (!$script:WriteStarted) {
        if ([BuyinNativeDesktop]::IsIconic($script:TargetHandle)) {
            [void][BuyinNativeDesktop]::FocusWindow($script:TargetHandle)
            if ([BuyinNativeDesktop]::IsIconic($script:TargetHandle)) {
                Stop-Bridge 'window_hidden' '原百应窗口已最小化，请恢复原窗口后重试。'
            }
        }
        if ([BuyinNativeDesktop]::GetForegroundWindow() -ne $script:TargetHandle) {
            [void][BuyinNativeDesktop]::SetForegroundWindow($script:TargetHandle)
            Start-Sleep -Milliseconds 150
            if ([BuyinNativeDesktop]::GetForegroundWindow() -ne $script:TargetHandle) {
                # Windows may reject SetForegroundWindow for a hidden controller. UIA focus
                # is allowed only on the already verified HWND and its official document.
                $verified = Get-Context $script:TargetHandle $script:TargetPid
                if (!$verified.LoggedIn) { Stop-Bridge 'login_expired' '原百应窗口尚未通过登录状态核对。' }
                try { $verified.Root.SetFocus() } catch {}
                Start-Sleep -Milliseconds 100
                if ([BuyinNativeDesktop]::GetForegroundWindow() -ne $script:TargetHandle) {
                    try { $verified.Document.SetFocus() } catch {}
                    Start-Sleep -Milliseconds 100
                }
            }
        }
        $script:WriteStarted = $true
    }
    Assert-Foreground
}

function Assert-NumericId([string]$Value, [string]$Label) {
    if ($Value -notmatch '^[0-9]{1,32}$' -or $Value -match '^0+$') { Stop-Bridge 'invalid_request' ($Label + '必须是有效的纯数字字符串。') }
}

function Test-ReportScope($Context, [string]$PromotionId, [string]$Sku) {
    if ($Context.Uri.AbsolutePath -cne '/dashboard/merch-picking-library/merch-promoting' -or $Context.Uri.Fragment) { return $false }
    $values = @{}
    foreach ($part in $Context.Uri.Query.TrimStart('?').Split('&')) {
        if (!$part) { continue }
        $pair = $part -split '=', 2
        $key = [Uri]::UnescapeDataString($pair[0]).ToLowerInvariant()
        $value = ''
        if ($pair.Count -eq 2) { $value = [Uri]::UnescapeDataString($pair[1]) }
        if ($values.ContainsKey($key)) { return $false }
        $values[$key] = $value
    }
    if (!$values.ContainsKey('id') -or $values['id'] -cne $PromotionId) { return $false }
    foreach ($key in @('promotionid','promotion_id','promotion-id')) {
        if ($values.ContainsKey($key) -and $values[$key] -cne $PromotionId) { return $false }
    }
    foreach ($key in @('productid','product_id','product-id','skuid','sku_id','sku','goodsid','goods_id')) {
        if ($values.ContainsKey($key) -and (!$Sku -or $values[$key] -cne $Sku)) { return $false }
    }
    return $true
}

function Navigate-Report($Context, [string]$PromotionId) {
    if (!$Context.LoggedIn) { Stop-Bridge 'login_expired' '原百应窗口登录状态不可用，请在原窗口处理后重试。' }
    if (Test-ReportScope $Context $PromotionId '') { return $Context }
    Start-Interaction
    $destination = 'https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=' + $PromotionId
    $current = Get-Context $script:TargetHandle $script:TargetPid
    if ($current.Uri.AbsoluteUri -cne $Context.Uri.AbsoluteUri -or !$current.LoggedIn) { Stop-Bridge 'page_changed' '原窗口的活动页面已变化，已停止导航。' }
    Assert-Foreground
    $current.Address.SetFocus()
    Assert-Foreground
    $focused = [System.Windows.Automation.AutomationElement]::FocusedElement
    if (![System.Windows.Automation.Automation]::Compare($focused, $current.Address)) { Stop-Bridge 'focus_changed' '未能确认原生地址栏焦点，已停止导航。' }
    $valuePattern = $null
    if (!$current.Address.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$valuePattern) -or $valuePattern.Current.IsReadOnly) {
        Stop-Bridge 'address_unavailable' '原生地址栏当前不能接受已校验的百应商品地址。'
    }
    $valuePattern.SetValue($destination)
    Assert-Foreground
    $focused = [System.Windows.Automation.AutomationElement]::FocusedElement
    if (![System.Windows.Automation.Automation]::Compare($focused, $current.Address) -or $valuePattern.Current.Value -cne $destination) {
        Stop-Bridge 'focus_changed' '地址栏焦点或地址发生变化，已停止导航。'
    }
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
    for ($attempt = 0; $attempt -lt 28; $attempt++) {
        Start-Sleep -Milliseconds 200
        Assert-Foreground
        try {
            $next = Get-Context $script:TargetHandle $script:TargetPid
            if ($next.LoginExpired) { Stop-Bridge 'login_expired' '原百应窗口提示登录失效，请在原窗口处理后重试。' }
            if (Test-ReportScope $next $PromotionId '') { return $next }
        } catch {
            if ($_.Exception.Data['bridgeCode'] -notin @('page_unavailable','address_unavailable')) { throw }
        }
    }
    Stop-Bridge 'page_unavailable' '百应商品决策页未在限定时间内完成加载。'
}

function Test-InTable($Element, $Document) {
    $cursor = $Element
    for ($depth = 0; $depth -lt 70 -and $cursor; $depth++) {
        if ($cursor.Current.ControlType -in @([System.Windows.Automation.ControlType]::Table,
            [System.Windows.Automation.ControlType]::DataGrid, [System.Windows.Automation.ControlType]::DataItem)) { return $true }
        if ([System.Windows.Automation.Automation]::Compare($cursor, $Document)) { break }
        $cursor = $script:Walker.GetParent($cursor)
    }
    return $false
}

function Assert-ProductSelectors($Context, [string]$PromotionId, [string]$Sku) {
    if (!(Test-ReportScope $Context $PromotionId $Sku)) { Stop-Bridge 'wrong_product' '当前活动页面的商品推广地址与本任务不一致。' }
    foreach ($node in $Context.Nodes) {
        if (!(Test-Shown $node)) { continue }
        $label = Get-Label $node
        if ($label -notmatch '^(?:商品\s*(?:ID|编号)|货品\s*(?:ID|编号)|SKU\s*(?:ID)?|推广\s*(?:ID|编号)|promotion[_ ]?id|product[_ ]?id)\s*[：:]?\s*(?:[0-9]{1,32})?$') { continue }
        if (Test-InTable $node $Context.Document) { continue }
        $isPromotion = $label -match '推广|promotion'
        $selectorId = $null
        if ($label -match '([0-9]{1,32})$') { $selectorId = $Matches[1] }
        else {
            $sibling = $script:Walker.GetNextSibling($node)
            if ($sibling -and (Get-Label $sibling) -match '^[0-9]{1,32}$') { $selectorId = Get-Label $sibling }
        }
        if ($selectorId -and (($isPromotion -and $selectorId -cne $PromotionId) -or (!$isPromotion -and $selectorId -cne $Sku))) {
            Stop-Bridge 'wrong_product' '当前页面显示的商品或推广编号与本任务不一致。'
        }
    }
}

function Get-VerifiedReportContext([string]$PromotionId, [string]$Sku) {
    if ($script:WriteStarted) { Assert-Foreground }
    $context = Get-Context $script:TargetHandle $script:TargetPid
    if ($context.LoginExpired -or !$context.LoggedIn) { Stop-Bridge 'login_expired' '原百应窗口登录状态不可用，请在原窗口处理后重试。' }
    Assert-ProductSelectors $context $PromotionId $Sku
    return $context
}

function Test-ControlSelected($Element) {
    $pattern = $null
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        return [bool]$pattern.Current.IsSelected
    }
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) {
        return ($pattern.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On)
    }
    $status = $Element.Current.ItemStatus
    if ($status -match '^(?i:selected|active|checked)$') { return $true }
    $class = $Element.Current.ClassName
    if ($class -match '(?i:inactive|unselected|not[-_]?active)') { return $false }
    return ($class -match '(?:^|[\s_-])(?:active|selected|checked)(?:[\s_-]|$)|activeItem')
}

function Get-ReportPanel($Context) {
    $panels = @($Context.Nodes | Where-Object {
        $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::Pane -and $_.Current.Name -match '带货内容'
    })
    if ($panels.Count -gt 1) {
        $panels = @($panels | Where-Object {
            @((Get-Kids $_) | Where-Object {
                $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button -and ((Get-Label $_) -replace '\s','') -eq '视频'
            }).Count -eq 1
        })
    }
    if ($panels.Count -gt 1) { Stop-Bridge 'ambiguous_control' '无法唯一确认本商品的带货内容面板。' }
    if ($panels.Count -eq 1) { return $panels[0] }
    return $null
}

function Get-ContentTab($Context) {
    $tabs = @($Context.Nodes | Where-Object {
        $_.Current.IsEnabled -and
        $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::TabItem -and
        (Get-Label $_) -match '^(?:(?:Tab|选项卡)\s+[0-9]+\s+(?:of|/|共)\s+[0-9]+\s+)?带货内容(?:$|\s|[（(]|[0-9])'
    })
    if ($tabs.Count -ne 1) {
        Stop-Bridge 'ambiguous_control' ('无法唯一确认百应官方带货内容标签（找到 ' + $tabs.Count + ' 个）。')
    }
    return $tabs[0]
}

function Get-VideoFilter($Panel) {
    $buttons = @((Get-Nodes $Panel) | Where-Object {
        $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button -and ((Get-Label $_) -replace '\s','') -eq '视频'
    })
    if ($buttons.Count -ne 1) { Stop-Bridge 'ambiguous_control' '无法唯一确认带货内容中的视频筛选。' }
    return $buttons[0]
}

function Get-MonthFilter($Panel) {
    $labels = @((Get-Nodes $Panel) | Where-Object { (Get-Label $_) -eq '近30天' })
    # Prefer the semantic button/tab. Otherwise use the unique text and its guarded point.
    $interactive = @($labels | Where-Object {
        $_.Current.ControlType -in @([System.Windows.Automation.ControlType]::Button,
            [System.Windows.Automation.ControlType]::TabItem, [System.Windows.Automation.ControlType]::RadioButton)
    })
    if ($interactive.Count -eq 1) { return $interactive[0] }
    if ($labels.Count -gt 1) {
        $labels = @($labels | Where-Object { $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::Text })
    }
    if ($labels.Count -ne 1) { Stop-Bridge 'ambiguous_control' '无法唯一确认带货内容中的近30天筛选。' }
    return $labels[0]
}

function Test-MonthSelected($Month, $Panel) {
    $cursor = $Month
    for ($depth = 0; $depth -lt 8 -and $cursor; $depth++) {
        if ([System.Windows.Automation.Automation]::Compare($cursor, $Panel)) { break }
        if (Test-ControlSelected $cursor) { return $true }
        $cursor = $script:Walker.GetParent($cursor)
    }
    return $false
}

function Show-ReportControl($Element, [string]$PromotionId, [string]$Sku) {
    Assert-Foreground
    $context = Get-VerifiedReportContext $PromotionId $Sku
    if (!(Test-Descendant $Element $context.Document)) { Stop-Bridge 'unowned_control' '目标控件不再属于当前百应商品文档。' }
    if (!(Test-Shown $Element)) {
        $scrollItem = $null
        if ($Element.TryGetCurrentPattern([System.Windows.Automation.ScrollItemPattern]::Pattern, [ref]$scrollItem)) {
            Assert-Foreground
            $scrollItem.ScrollIntoView()
            Start-Sleep -Milliseconds 120
        }
    }
    if (!(Test-Shown $Element)) {
        $cursor = $script:Walker.GetParent($Element)
        for ($depth = 0; $depth -lt 30 -and $cursor; $depth++) {
            if (!(Test-Descendant $cursor $context.Document)) { break }
            $scroll = $null
            if ($cursor.TryGetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern, [ref]$scroll) -and $scroll.Current.VerticallyScrollable) {
                for ($step = 0; $step -lt 4 -and !(Test-Shown $Element); $step++) {
                    Assert-Foreground
                    $targetRect = $Element.Current.BoundingRectangle
                    $viewport = $cursor.Current.BoundingRectangle
                    $direction = [System.Windows.Automation.ScrollAmount]::LargeIncrement
                    if (!$targetRect.IsEmpty -and $targetRect.Bottom -lt $viewport.Top) { $direction = [System.Windows.Automation.ScrollAmount]::LargeDecrement }
                    $scroll.Scroll([System.Windows.Automation.ScrollAmount]::NoAmount, $direction)
                    Start-Sleep -Milliseconds 100
                }
                break
            }
            $cursor = $script:Walker.GetParent($cursor)
        }
    }
    if (!(Test-Shown $Element) -or !$Element.Current.IsEnabled) { Stop-Bridge 'control_hidden' '需要操作的百应控件尚未显示或不可用。' }
}

function Get-GuardedPoint($Element, [string]$PromotionId, [string]$Sku, $ExpectedPoint) {
    Assert-Foreground
    $context = Get-VerifiedReportContext $PromotionId $Sku
    if (!(Test-Descendant $Element $context.Document) -or !(Test-Shown $Element) -or !$Element.Current.IsEnabled) {
        Stop-Bridge 'unowned_control' '需要操作的控件已离开本商品可见文档。'
    }
    $point = New-Object System.Windows.Point
    if ($null -ne $ExpectedPoint) {
        $point = $ExpectedPoint
        if (!$Element.Current.BoundingRectangle.Contains($point)) { Stop-Bridge 'control_changed' '百应目标控件的位置已发生变化，已停止点击。' }
    } elseif (!$Element.TryGetClickablePoint([ref]$point)) {
        $bounds = $Element.Current.BoundingRectangle
        if ($bounds.IsEmpty -or $bounds.Width -le 0 -or $bounds.Height -le 0) { Stop-Bridge 'control_hidden' '无法确认百应目标控件的原生可点击位置。' }
        $point = New-Object System.Windows.Point(($bounds.Left + $bounds.Width / 2), ($bounds.Top + $bounds.Height / 2))
    }
    $nativePoint = New-Object BuyinNativeDesktop+POINT
    $nativePoint.X = [int]$point.X
    $nativePoint.Y = [int]$point.Y
    if ([BuyinNativeDesktop]::GetAncestor([BuyinNativeDesktop]::WindowFromPoint($nativePoint), 2) -ne $script:TargetHandle) {
        Stop-Bridge 'window_obscured' '原百应目标控件被其他窗口遮挡，已停止操作。'
    }
    $shown = [System.Windows.Automation.AutomationElement]::FromPoint($point)
    if (!(Test-Descendant $shown $Element)) { Stop-Bridge 'control_obscured' '目标位置上的实际控件与百应目标控件不一致，已停止操作。' }
    Assert-Foreground
    return $point
}

function Invoke-ReportControl($Element, [string]$PromotionId, [string]$Sku, [switch]$Select) {
    Show-ReportControl $Element $PromotionId $Sku
    $context = Get-VerifiedReportContext $PromotionId $Sku
    if (!(Test-Descendant $Element $context.Document) -or !(Test-Shown $Element) -or !$Element.Current.IsEnabled) {
        Stop-Bridge 'unowned_control' '需要操作的控件已离开本商品可见文档。'
    }
    $pattern = $null
    if ($Select -and $Element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        Assert-Foreground
        $pattern.Select()
        return
    }
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        Assert-Foreground
        $pattern.Invoke()
        return
    }
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        Assert-Foreground
        $pattern.Select()
        return
    }
    # No blind coordinates: the point has native HWND, active page, and UIA ancestry checks.
    $point = Get-GuardedPoint $Element $PromotionId $Sku
    Assert-Foreground
    [void][BuyinNativeDesktop]::SetCursorPos([int]$point.X, [int]$point.Y)
    $point = Get-GuardedPoint $Element $PromotionId $Sku $point
    if (![BuyinNativeDesktop]::ClickAtVerifiedPoint($script:TargetHandle, [int]$point.X, [int]$point.Y)) {
        Stop-Bridge 'focus_changed' '鼠标、前台焦点或窗口遮挡状态已变化，已停止点击。'
    }
}

function Wait-ReportState([string]$PromotionId, [string]$Sku, [scriptblock]$Check, [string]$Message) {
    for ($attempt = 0; $attempt -lt 9; $attempt++) {
        Assert-TimeBudget
        Start-Sleep -Milliseconds 150
        try {
            $context = Get-VerifiedReportContext $PromotionId $Sku
            if (& $Check $context) { return $context }
        } catch {
            if ($_.Exception.Data['bridgeCode'] -ne 'page_unavailable') { throw }
        }
    }
    Stop-Bridge 'report_not_ready' $Message
}

function Get-ReportGrid($Panel) {
    $headers = @((Get-Nodes $Panel) | Where-Object { (Get-Label $_) -in @('结算金额','本品结算金额') })
    $found = @()
    foreach ($header in $headers) {
        $pattern = $null
        if (!$header.TryGetCurrentPattern([System.Windows.Automation.GridItemPattern]::Pattern, [ref]$pattern)) { continue }
        if ($pattern.Current.Row -ne 0 -or $pattern.Current.Column -lt 0 -or !$pattern.Current.ContainingGrid) { continue }
        $found += [pscustomobject]@{ Grid=$pattern.Current.ContainingGrid; MoneyHeader=$header; MoneyColumn=$pattern.Current.Column; HeaderRow=0 }
    }
    if ($found.Count -gt 1) { Stop-Bridge 'ambiguous_table' '本商品带货内容中存在多个结算金额表头，无法唯一确认榜单。' }
    if ($found.Count -eq 1) { return $found[0] }
    return $null
}

function Test-SettlementDescending($GridInfo) {
    $status = $GridInfo.MoneyHeader.Current.ItemStatus
    if ($status -eq 'descending') { return $true }
    if ($status -eq 'ascending') { return $false }
    $arrows = @(Get-Nodes $GridInfo.MoneyHeader)
    $down = @($arrows | Where-Object { $_.Current.ClassName -match '(sorter-down|caret-down)' -and (Test-ControlSelected $_) })
    $up = @($arrows | Where-Object { $_.Current.ClassName -match '(sorter-up|caret-up)' -and (Test-ControlSelected $_) })
    return ($down.Count -eq 1 -and $up.Count -eq 0)
}

function Get-FirstPageControl($Panel) {
    $pages = @((Get-Nodes $Panel) | Where-Object {
        $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::ListItem -and
        (Get-Label $_) -eq '1' -and $_.Current.ClassName -match 'pagination-item'
    })
    if ($pages.Count -ne 1) { Stop-Bridge 'page_unverified' '无法唯一确认官方榜单的第一页控件。' }
    return $pages[0]
}

function Test-SourceExhausted($Panel, $GridInfo, [int]$DataRowCount) {
    if (!$Panel -or !$GridInfo -or $DataRowCount -lt 1 -or $DataRowCount -ge 10) { return $false }
    $gridPattern = $null
    if (!$GridInfo.Grid.TryGetCurrentPattern([System.Windows.Automation.GridPattern]::Pattern, [ref]$gridPattern) -or
        $gridPattern.Current.RowCount -ne ($DataRowCount + 1)) { return $false }
    $firstPage = Get-FirstPageControl $Panel
    if (!(Test-ControlSelected $firstPage)) { return $false }
    $pagination = $script:Walker.GetParent($firstPage)
    if (!$pagination -or $pagination.Current.ControlType -ne [System.Windows.Automation.ControlType]::List -or
        $pagination.Current.ClassName -notmatch '(?:^|\s)\S*pagination(?:\s|$)') { return $false }
    $nodes = @(Get-Nodes $pagination)
    $next = @($nodes | Where-Object {
        $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::ListItem -and
        $_.Current.ClassName -match '(?:^|\s)\S*pagination-next(?:\s|$)'
    })
    if ($next.Count -ne 1) { return $false }
    # Use the official control's explicit disabled marker, not an inherited disabled
    # state that could merely mean the entire page is loading or blocked by a modal.
    $disabled = $next[0].Current.ClassName -match '(?:^|\s)\S*pagination-disabled(?:\s|$)' -or
        $next[0].Current.ItemStatus -match '^(?i:disabled|unavailable|不可用|已禁用)$'
    if (!$disabled) { return $false }
    foreach ($node in $nodes) {
        $class = $node.Current.ClassName
        if ($class -match 'pagination-jump|pagination-item-ellipsis|pagination-simple-pager') { return $false }
        $label = Get-Label $node
        if ($label -match '^(?:(?:Page|第)\s*)?(?<page>[0-9]+)(?:\s*页)?$') {
            $number = 0L
            if (![long]::TryParse($Matches['page'], [ref]$number) -or $number -ne 1) { return $false }
        }
        if ($class -match 'pagination-item-(?<page>[0-9]+)(?:\s|$)' -and $Matches['page'] -ne '1') { return $false }
    }
    return $true
}

function Convert-VideoCaption([string]$Text) {
    if ($Text -notmatch '^(?<caption>[\s\S]+?)\s+视频发布时间\s*[:：]?\s*(?<date>[0-9]{4}[/-][0-9]{2}[/-][0-9]{2})\s*$') {
        Stop-Bridge 'incomplete_caption' '官方视频单元格未提供可可靠拆分的完整文案和发布时间。'
    }
    $caption = $Matches['caption'].Trim()
    $sourceDate = $Matches['date']
    # An ellipsis inside an author's caption is ordinary punctuation. Only an
    # unfinished ending is evidence of truncation, as in the saved-row validator.
    if (!$caption -or $caption -match '(?:…|\.{3})$') { Stop-Bridge 'incomplete_caption' '官方视频文案末尾带有省略标记，不能作为完整原文保存。' }
    $published = [DateTime]::MinValue
    if (![DateTime]::TryParseExact($sourceDate.Replace('/','-'), 'yyyy-MM-dd',
        [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$published)) {
        Stop-Bridge 'invalid_date' '官方视频单元格中的发布时间无效。'
    }
    $chinaNow = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTimeOffset]::UtcNow, 'China Standard Time')
    if ($published.Date -gt $chinaNow.Date) { Stop-Bridge 'invalid_date' '官方视频发布时间晚于当前中国日期。' }
    return [pscustomobject]@{ Description=$caption; PublishedAt=$published.ToString('yyyy-MM-dd'); SourcePublishedDate=$sourceDate }
}

function ConvertTo-PublicWorkUrl([string]$Value) {
    # Only IDs from a genuine work route qualify. Never derive a video ID from
    # a redirect, short link, profile route, or a query parameter.
    $workId = $null
    if ($Value -cmatch '^https://(?i:(?:www\.)?douyin\.com)/video/(?<id>[0-9]{13,32})/?(?:\?[^#]*)?$') {
        $workId = $Matches['id']
    } elseif ($Value -cmatch '^https://(?i:www\.iesdouyin\.com)/share/video/(?<id>[0-9]{13,32})/?(?:\?[^#]*)?$') {
        $workId = $Matches['id']
    } else { return $null }
    $uri = $null
    if (![Uri]::TryCreate($Value, [UriKind]::Absolute, [ref]$uri) -or $uri.Scheme -ne 'https' -or $uri.UserInfo -or
        !$uri.IsDefaultPort -or $uri.DnsSafeHost -notin @('www.douyin.com','douyin.com','www.iesdouyin.com')) { return $null }
    return ('https://www.douyin.com/video/' + $workId)
}

function Get-PublicWorkUrl($Cell) {
    $links = @()
    foreach ($node in @($Cell) + @(Get-Nodes $Cell)) {
        if ($node.Current.ControlType -ne [System.Windows.Automation.ControlType]::Hyperlink) { continue }
        $value = $null
        if (!$node.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$value)) { continue }
        $url = ConvertTo-PublicWorkUrl $value.Current.Value
        if ($url) { $links += $url }
    }
    $links = @($links | Sort-Object -Unique)
    if ($links.Count -eq 1) { return $links[0] }
    return $null
}

function Assert-UniqueOfficialRow([hashtable]$SeenContent, [hashtable]$SeenUrls, [hashtable]$SeenNativeCells,
    [string]$Identity, [string]$WorkUrl, [string]$NativeCellId, [bool]$ExhaustedPartial) {
    if (!$NativeCellId -or $SeenNativeCells.ContainsKey($NativeCellId)) {
        Stop-Bridge 'duplicate_rows' '官方榜单出现重复的原生视频单元格，无法确认独立原行。'
    }
    if ($WorkUrl -and $SeenUrls.ContainsKey($WorkUrl)) {
        Stop-Bridge 'duplicate_rows' '官方榜单存在重复的真实作品链接，已停止保存。'
    }
    # Equal captions do not prove equal videos. The user explicitly permits these
    # independent official rows only in a partial report whose source is exhausted.
    if ($SeenContent.ContainsKey($Identity) -and !$ExhaustedPartial) {
        Stop-Bridge 'duplicate_rows' '官方前十行存在相同文案且无法确认唯一的作品，已停止保存。'
    }
    $SeenNativeCells[$NativeCellId] = $true
    $SeenContent[$Identity] = $true
    if ($WorkUrl) { $SeenUrls[$WorkUrl] = $true }
}

function Read-OfficialRows($GridInfo, [string]$SourceUrl, $Panel) {
    $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::IsGridItemPatternAvailableProperty, $true)
    $cells = @($GridInfo.Grid.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition))
    $headerCells = @{}
    $rows = @{}
    foreach ($cell in $cells) {
        Assert-TimeBudget
        $pattern = $null
        if (!$cell.TryGetCurrentPattern([System.Windows.Automation.GridItemPattern]::Pattern, [ref]$pattern)) { continue }
        if (![System.Windows.Automation.Automation]::Compare($pattern.Current.ContainingGrid, $GridInfo.Grid)) { continue }
        $row = [int]$pattern.Current.Row
        $column = [int]$pattern.Current.Column
        if ($pattern.Current.RowSpan -ne 1 -or $pattern.Current.ColumnSpan -ne 1 -or $column -lt 0 -or $row -lt 0) {
            Stop-Bridge 'table_changed' '官方榜单出现合并或无法识别的单元格，已停止读取。'
        }
        if ($row -eq 0) {
            if ($headerCells.ContainsKey($column)) { Stop-Bridge 'table_changed' '官方表头列位置重复，无法可靠映射。' }
            $headerCells[$column] = $cell
        } elseif ($row -ge 1) {
            if (!$rows.ContainsKey($row)) { $rows[$row] = @{} }
            if ($rows[$row].ContainsKey($column)) { Stop-Bridge 'duplicate_rows' '官方榜单行列位置重复，无法确认唯一排名。' }
            $rows[$row][$column] = $cell
        }
    }
    $columns = @{}
    foreach ($column in $headerCells.Keys) {
        $name = (Get-Label $headerCells[$column]) -replace '\s',''
        $meaning = $null
        if ($name -in @('视频信息','视频/图文信息','视频作品','作品信息')) { $meaning = 'video' }
        if ($name -in @('达人信息','带货达人','达人昵称','作者信息','创作者')) { $meaning = 'author' }
        if ($name -in @('销量','本品销量','商品销量')) { $meaning = 'sales' }
        if ($name -in @('结算金额','本品结算金额')) { $meaning = 'settlement' }
        if ($meaning) {
            if ($columns.ContainsKey($meaning)) { Stop-Bridge 'ambiguous_table' '官方表格中存在重复的必要指标列。' }
            $columns[$meaning] = [int]$column
        }
    }
    foreach ($meaning in @('video','author','sales','settlement')) {
        if (!$columns.ContainsKey($meaning)) { Stop-Bridge 'table_changed' '官方列表缺少视频、达人、销量或结算金额列，不能可靠读取。' }
    }
    if ($columns['settlement'] -ne $GridInfo.MoneyColumn) { Stop-Bridge 'sort_unverified' '正在排序的结算列与读取的结算列不一致。' }
    if ($rows.Count -lt 1) { Stop-Bridge 'insufficient_rows' '当前官方第一页尚无可核对的视频数据，已停止保存。' }
    $captureCount = [Math]::Min(10, $rows.Count)
    $exhaustedPartial = $false
    if ($captureCount -lt 10) {
        for ($rank = 1; $rank -le $captureCount; $rank++) {
            if (!$rows.ContainsKey($rank) -or $rows[$rank].Count -ne $headerCells.Count) {
                Stop-Bridge 'incomplete_rows' '部分榜单的官方数据行未连续、完整呈现，已停止保存。'
            }
            foreach ($column in $headerCells.Keys) {
                if (!$rows[$rank].ContainsKey($column)) { Stop-Bridge 'incomplete_rows' '部分榜单存在尚未呈现的官方单元格，已停止保存。' }
            }
        }
        if (!(Test-SourceExhausted $Panel $GridInfo $captureCount)) {
            Stop-Bridge 'source_not_exhausted' ('当前仅能读取 ' + $captureCount + ' 条视频，尚未证实官方第一页已耗尽来源，已停止保存部分榜单。')
        }
        $exhaustedPartial = $true
    }
    $result = @()
    $seen = @{}
    $seenUrls = @{}
    $seenNativeCells = @{}
    for ($rank = 1; $rank -le $captureCount; $rank++) {
        if (!$rows.ContainsKey($rank)) { Stop-Bridge 'insufficient_rows' '官方榜单排名不连续。' }
        $rowCells = $rows[$rank]
        foreach ($meaning in @('video','author','sales','settlement')) {
            if (!$rowCells.ContainsKey($columns[$meaning])) { Stop-Bridge 'incomplete_rows' '官方榜单前十行中存在缺失的必要单元格。' }
        }
        $videoCell = $rowCells[$columns['video']]
        $caption = Convert-VideoCaption (Get-Label $videoCell)
        $author = ((Get-Label $rowCells[$columns['author']]) -split '\s+粉丝数\s*[:：]?\s*', 2)[0].Trim()
        if (!$author -or $author -match '…|\.{3}') { Stop-Bridge 'incomplete_author' '官方达人姓名为空或已截断。' }
        $settlement = Get-Label $rowCells[$columns['settlement']]
        $sales = Get-Label $rowCells[$columns['sales']]
        if ($settlement -notmatch '[0-9]' -or $sales -notmatch '[0-9]' -or $settlement -match '…|\.{3}' -or $sales -match '…|\.{3}') {
            Stop-Bridge 'incomplete_metrics' '官方结算金额或销量为空、占位或截断。'
        }
        # A repeated caption and publish date can still be two different official
        # rows when their settlement/sales bands differ. Only a row identical in
        # every captured field is treated as a duplicate without a work link.
        $identity = ($author -replace '\s+',' ') + [char]0x1f + $caption.PublishedAt + [char]0x1f +
            ($caption.Description -replace '\s+',' ') + [char]0x1f + $settlement + [char]0x1f + $sales
        $workUrl = Get-PublicWorkUrl $videoCell
        $nativeCellId = $videoCell.GetRuntimeId() -join '-'
        Assert-UniqueOfficialRow $seen $seenUrls $seenNativeCells $identity $workUrl $nativeCellId $exhaustedPartial
        $result += [ordered]@{ settlementRank=$rank; title=$caption.Description; description=$caption.Description; author=$author;
            publishedAt=$caption.PublishedAt; sourcePublishedDate=$caption.SourcePublishedDate;
            settlementAmountText=$settlement; salesVolumeText=$sales; url=$workUrl; sourceUrl=$SourceUrl }
    }
    return $result
}

function Capture-Report($Context, [string]$PromotionId, [string]$Sku) {
    if (!$Context.LoggedIn -or $Context.LoginExpired) { Stop-Bridge 'login_expired' '原百应窗口登录状态不可用。' }
    Assert-ProductSelectors $Context $PromotionId $Sku
    Start-Interaction
    $context = Get-VerifiedReportContext $PromotionId $Sku
    $tab = $null
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try { $tab = Get-ContentTab $context; break } catch {
            if ($_.Exception.Data['bridgeCode'] -ne 'ambiguous_control') { throw }
            Start-Sleep -Milliseconds 500
            $context = Get-VerifiedReportContext $PromotionId $Sku
        }
    }
    if (!$tab) { Stop-Bridge 'ambiguous_control' '无法唯一确认百应官方带货内容标签。' }
    if (!(Test-ControlSelected $tab)) {
        Invoke-ReportControl $tab $PromotionId $Sku -Select
        $context = Wait-ReportState $PromotionId $Sku {
            param($current) (Test-ControlSelected (Get-ContentTab $current)) -and $null -ne (Get-ReportPanel $current)
        } '带货内容标签尚未完成切换。'
    }
    $panel = Get-ReportPanel $context
    if (!$panel) { Stop-Bridge 'report_not_ready' '尚未显示本商品的带货内容面板。' }
    $video = Get-VideoFilter $panel
    if (!(Test-ControlSelected $video)) {
        Invoke-ReportControl $video $PromotionId $Sku
        $context = Wait-ReportState $PromotionId $Sku {
            param($current) $content = Get-ReportPanel $current
            $content -and (Test-ControlSelected (Get-VideoFilter $content))
        } '未能确认官方视频筛选已选中。'
        $panel = Get-ReportPanel $context
    }
    $month = Get-MonthFilter $panel
    if (!(Test-MonthSelected $month $panel)) {
        Invoke-ReportControl $month $PromotionId $Sku
        $context = Wait-ReportState $PromotionId $Sku {
            param($current) $content = Get-ReportPanel $current
            $content -and (Test-MonthSelected (Get-MonthFilter $content) $content)
        } '未能确认官方近30天筛选已选中。'
        $panel = Get-ReportPanel $context
    }
    $icons = @((Get-Nodes $panel) | Where-Object { $_.Current.ClassName -match '__listIcon_' })
    if ($icons.Count -ne 1) { Stop-Bridge 'ambiguous_control' '无法唯一确认本商品官方列表视图控件。' }
    $grid = Get-ReportGrid $panel
    if (!$grid) {
        Invoke-ReportControl $icons[0] $PromotionId $Sku
        $context = Wait-ReportState $PromotionId $Sku {
            param($current) $content = Get-ReportPanel $current
            $content -and $null -ne (Get-ReportGrid $content)
        } '官方列表视图未在限定时间内出现。'
        $panel = Get-ReportPanel $context
        $grid = Get-ReportGrid $panel
    }
    for ($attempt = 0; $attempt -lt 3 -and !(Test-SettlementDescending $grid); $attempt++) {
        Invoke-ReportControl $grid.MoneyHeader $PromotionId $Sku
        Start-Sleep -Milliseconds 250
        $context = Get-VerifiedReportContext $PromotionId $Sku
        $panel = Get-ReportPanel $context
        $grid = Get-ReportGrid $panel
        if (!$grid) { Stop-Bridge 'report_not_ready' '官方列表正在刷新，请加载完成后重试。' }
    }
    if (!(Test-SettlementDescending $grid)) { Stop-Bridge 'sort_unverified' '官方结算金额列尚未明确标示降序，已停止读取。' }
    $firstPage = Get-FirstPageControl $panel
    if (!(Test-ControlSelected $firstPage)) {
        Invoke-ReportControl $firstPage $PromotionId $Sku
        $context = Wait-ReportState $PromotionId $Sku {
            param($current) $content = Get-ReportPanel $current
            $content -and (Test-ControlSelected (Get-FirstPageControl $content))
        } '未能确认官方榜单第一页已选中。'
    }
    # Require two stable readbacks after filters/sort/page updates; stale render rows are rejected.
    $sourceUrl = 'https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=' + $PromotionId
    $stableRows = $null
    $stableSignature = $null
    $sortField = $null
    for ($attempt = 0; $attempt -lt 5; $attempt++) {
        Start-Sleep -Milliseconds 250
        $context = Get-VerifiedReportContext $PromotionId $Sku
        $panel = Get-ReportPanel $context
        if (!$panel -or !(Test-ControlSelected (Get-ContentTab $context)) -or
            !(Test-ControlSelected (Get-VideoFilter $panel)) -or !(Test-MonthSelected (Get-MonthFilter $panel) $panel) -or
            !(Test-ControlSelected (Get-FirstPageControl $panel))) { Stop-Bridge 'scope_changed' '视频、近30天或第一页状态发生变化，已停止读取。' }
        $grid = Get-ReportGrid $panel
        if (!$grid -or !(Test-SettlementDescending $grid)) { Stop-Bridge 'sort_unverified' '读取期间官方结算金额降序状态发生变化。' }
        $busy = @((Get-Nodes $panel) | Where-Object { (Test-Shown $_) -and
            ($_.Current.ClassName -match 'spin-spinning|loading-active' -or (Get-Label $_) -in @('加载中','加载中...','正在加载','正在加载...')) })
        if ($busy.Count) { continue }
        try { $rows = @(Read-OfficialRows $grid $sourceUrl $panel) }
        catch {
            if ($_.Exception.Data['bridgeCode'] -in @('insufficient_rows','incomplete_rows','source_not_exhausted') -and $attempt -lt 4) { continue }
            throw
        }
        $signature = $rows | ConvertTo-Json -Depth 5 -Compress
        if ($stableSignature -ceq $signature) { $stableRows = $rows; $sortField = Get-Label $grid.MoneyHeader; break }
        $stableSignature = $signature
    }
    if (!$stableRows -or $stableRows.Count -lt 1 -or $stableRows.Count -gt 10) { Stop-Bridge 'report_not_ready' '未能在限定时间内读取稳定、完整的官方数据行。' }
    Assert-Foreground
    $finalContext = Get-VerifiedReportContext $PromotionId $Sku
    $finalPanel = Get-ReportPanel $finalContext
    if (!$finalPanel -or !(Test-ControlSelected (Get-ContentTab $finalContext)) -or
        !(Test-ControlSelected (Get-VideoFilter $finalPanel)) -or !(Test-MonthSelected (Get-MonthFilter $finalPanel) $finalPanel) -or
        !(Test-ControlSelected (Get-FirstPageControl $finalPanel))) { Stop-Bridge 'scope_changed' '读取完成时官方筛选或页码已变化，已停止保存。' }
    $finalGrid = Get-ReportGrid $finalPanel
    if (!$finalGrid -or !(Test-SettlementDescending $finalGrid) -or (Get-Label $finalGrid.MoneyHeader) -cne $sortField) {
        Stop-Bridge 'sort_unverified' '读取完成时官方结算金额排序已变化，已停止保存。'
    }
    $partial = $stableRows.Count -lt 10
    if ($partial -and !(Test-SourceExhausted $finalPanel $finalGrid $stableRows.Count)) {
        Stop-Bridge 'source_not_exhausted' '读取完成时已无法证明官方来源耗尽，已停止保存部分榜单。'
    }
    $observed = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTimeOffset]::UtcNow, 'China Standard Time')
    $report = [ordered]@{
        productId=$Sku; promotionId=$PromotionId; reportUrl=$sourceUrl; rankingMetric='settlement'; periodLabel='近30天';
        observedOn=$observed.ToString('yyyy-MM-dd'); observedAt=$observed.ToString('o'); sortVerified=$true;
        sortField=$sortField; sortDirection='desc'; page=1; partial=[bool]$partial; availableRows=$stableRows.Count; rows=$stableRows }
    if ($partial) { $report['sourceExhausted'] = $true }
    return [ordered]@{ ok=$true; window=(Get-PublicWindow $finalContext); report=$report }
}

try {
    if (!$Payload -or $Payload.Length -gt 12000) { Stop-Bridge 'invalid_request' '缺少有效的百应窗口操作参数。' }
    try { $request = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Payload)) | ConvertFrom-Json }
    catch { Stop-Bridge 'invalid_request' '百应窗口操作参数不是有效的 UTF-8 JSON。' }
    if ($request.action -notin @('find','inspect','navigate','capture','find-product')) { Stop-Bridge 'invalid_request' '不支持此百应窗口操作。' }
    if ($request.action -eq 'find') { $script:Deadline = [DateTime]::UtcNow.AddSeconds(25) }
    if ($request.action -eq 'capture') { $script:Deadline = [DateTime]::UtcNow.AddSeconds(43) }
    if ($request.action -eq 'find-product') { $script:Deadline = [DateTime]::UtcNow.AddSeconds(85) }
    Initialize-Bridge
    if ($request.action -eq 'find') { $result = Find-ExistingWindow $request }
    elseif ($request.action -eq 'find-product') {
        if (!$request.handle -or !$request.pid -or [long]$request.handle -le 0 -or [int]$request.pid -le 0) { Stop-Bridge 'invalid_request' '请提供原百应窗口的 HWND 和 PID。' }
        $script:TargetHandle = [IntPtr]([long]$request.handle)
        $script:TargetPid = [int]$request.pid
        Assert-NumericId ([string]$request.sku) '商品编号'
        $result = Find-ProductDecision $script:TargetHandle $script:TargetPid ([string]$request.sku) ([string]$request.name)
    }
    else {
        if (!$request.handle -or !$request.pid -or [long]$request.handle -le 0 -or [int]$request.pid -le 0) { Stop-Bridge 'invalid_request' '请提供原百应窗口的 HWND 和 PID。' }
        $script:TargetHandle = [IntPtr]([long]$request.handle)
        $script:TargetPid = [int]$request.pid
        $explicit = $request.action -eq 'navigate' -or $request.action -eq 'capture'
        if ($explicit) {
            Assert-NumericId ([string]$request.promotionId) '商品推广编号'
            if ($request.action -eq 'capture') { Assert-NumericId ([string]$request.sku) '商品编号' }
            Restore-ExplicitWindow $script:TargetHandle $script:TargetPid
        }
        $context = if ($explicit) { Get-ActionContext $script:TargetHandle $script:TargetPid ([string]$request.promotionId) }
                   else { Get-Context $script:TargetHandle $script:TargetPid }
        switch ($request.action) {
            'inspect' { $result = [ordered]@{ ok=$true; window=(Get-PublicWindow $context); loginExpired=[bool]$context.LoginExpired } }
            'navigate' { $next = Navigate-Report $context ([string]$request.promotionId); $result = [ordered]@{ ok=$true; window=(Get-PublicWindow $next); loginExpired=[bool]$next.LoginExpired } }
            'capture' { $result = Capture-Report $context ([string]$request.promotionId) ([string]$request.sku) }
        }
    }
} catch {
    $code = $_.Exception.Data['bridgeCode']
    $message = $_.Exception.Message
    $unexpected = !$code
    if ($unexpected) { $code = 'native_error'; $message = '无法读取原百应窗口，请确认原窗口仍打开、地址栏可见且页面已加载完成。' }
    $result = [ordered]@{ ok=$false; code=[string]$code; error=[string]$message }
    if ($unexpected) {
        # Safe diagnostics contain no exception message, page text, account data, or URL.
        $result['exceptionType'] = $_.Exception.GetType().FullName
        $result['line'] = $_.InvocationInfo.ScriptLineNumber
    }
}
[Console]::WriteLine(($result | ConvertTo-Json -Depth 12 -Compress))
