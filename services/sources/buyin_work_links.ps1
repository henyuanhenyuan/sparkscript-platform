param([string]$Payload)
$ErrorActionPreference = 'Stop'
$request = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Payload)) | ConvertFrom-Json
$bridgePath = [IO.Path]::GetFullPath([string]$request.bridgeFile)
$expectedBridge = if ($PSScriptRoot) { [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'buyin_native.ps1')) } else { $null }
if (($expectedBridge -and $bridgePath -ne $expectedBridge) -or [IO.Path]::GetFileName($bridgePath) -ne 'buyin_native.ps1') {
    throw 'Unexpected bridgeFile path.'
}
$bridge = [IO.File]::ReadAllText($bridgePath, [Text.Encoding]::UTF8)
$splitAt = $bridge.LastIndexOf([char]10 + 'try {')
if ($splitAt -le 0) { throw 'Invalid bridge script layout.' }
. ([scriptblock]::Create($bridge.Substring(0, $splitAt)))

function Select-NewWorkTabId($Before, $After) {
    if (!$Before.Count -or @($Before | Select-Object -Unique).Count -ne $Before.Count -or
        @($After | Select-Object -Unique).Count -ne $After.Count -or @($Before | Where-Object { $_ -notin $After }).Count) {
        Stop-Bridge 'tabs_changed' '浏览器原有标签页发生变化，已停止作品链接读取。'
    }
    $created = @($After | Where-Object { $_ -notin $Before })
    if ($created.Count -ne 1) { Stop-Bridge 'new_tab_unverified' '无法唯一确认由本条官方视频打开的新标签页。' }
    return $created[0]
}

function Test-BrowserChrome($Element, $Root) {
    $cursor = $Element
    for ($depth = 0; $depth -lt 70 -and $cursor; $depth++) {
        if ($cursor.Current.ControlType -eq [System.Windows.Automation.ControlType]::Document) { return $false }
        if ([System.Windows.Automation.Automation]::Compare($cursor, $Root)) { return $true }
        $cursor = $script:Walker.GetParent($cursor)
    }
    return $false
}

function Get-BrowserTabs($Root) {
    $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::TabItem)
    return @($Root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition) | Where-Object { Test-BrowserChrome $_ $Root })
}

function Get-TabId($Tab) { return ($Tab.GetRuntimeId() -join '-') }

function Read-ActiveWork($Root, $Tab) {
    Assert-Foreground
    if (!(Test-ControlSelected $Tab)) { return $null }
    $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
    $addresses = @($Root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition) | Where-Object {
        (Test-Shown $_) -and $_.Current.ProcessId -eq $script:TargetPid -and
        ($_.Current.ClassName -eq 'OmniboxViewViews' -or $_.Current.Name -match '^(地址和搜索栏|地址与搜索栏|地址栏和搜索栏|地址栏|Address and search bar|Address bar|Search or enter web address)$') -and
        (Test-BrowserChrome $_ $Root)
    })
    if ($addresses.Count -ne 1) { return $null }
    $value = $null
    if (!$addresses[0].TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$value)) { return $null }
    $url = ConvertTo-PublicWorkUrl $value.Current.Value
    if (!$url) { return $null }
    $documents = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
    $matches = @($Root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $documents) | Where-Object {
        if (!(Test-Shown $_)) { return $false }
        $documentValue = $null
        $_.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$documentValue) -and
            (ConvertTo-PublicWorkUrl $documentValue.Current.Value) -ceq $url
    })
    if ($matches.Count -eq 1) { return $url }
    return $null
}

function Restore-SourceTab($Tab, [string]$PromotionId, [string]$Sku) {
    Assert-Foreground
    $pattern = $null
    if (!$Tab.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        Stop-Bridge 'source_tab_changed' '原百应标签页已变化，请切回本商品榜单后重试。'
    }
    $pattern.Select()
    for ($attempt = 0; $attempt -lt 12; $attempt++) {
        Start-Sleep -Milliseconds 100
        try { [void](Get-VerifiedReportContext $PromotionId $Sku); return }
        catch { if ($_.Exception.Data['bridgeCode'] -notin @('page_unavailable','wrong_page')) { throw } }
    }
    Stop-Bridge 'source_tab_changed' '未能回到原百应商品榜单，请切回该标签页后重试。'
}

function Read-RowWorkUrl($Context, $Grid, $Row, [string]$PromotionId, [string]$Sku) {
    $script:LinkRow = $Row.settlementRank
    $script:LinkPhase = 'locate-row'
    $videoColumn = $null
    $cells = @()
    foreach ($cell in @(Get-Nodes $Grid.Grid)) {
        $pattern = $null
        if (!$cell.TryGetCurrentPattern([System.Windows.Automation.GridItemPattern]::Pattern, [ref]$pattern) -or
            ![System.Windows.Automation.Automation]::Compare($pattern.Current.ContainingGrid, $Grid.Grid)) { continue }
        if ($pattern.Current.Row -eq 0 -and ((Get-Label $cell) -replace '\s','') -in @('视频信息','视频/图文信息','视频作品','作品信息')) {
            $videoColumn = $pattern.Current.Column
        }
        if ($pattern.Current.Row -eq $Row.settlementRank) { $cells += [pscustomobject]@{ Element=$cell; Column=$pattern.Current.Column } }
    }
    $matches = @($cells | Where-Object { $_.Column -eq $videoColumn })
    if ($matches.Count -ne 1) { Stop-Bridge 'row_changed' '原榜视频单元格已变化，已停止补链。' }
    $cell = $matches[0].Element
    $caption = Convert-VideoCaption (Get-Label $cell)
    if ($caption.Description -cne $Row.description -or $caption.PublishedAt -cne $Row.publishedAt) {
        Stop-Bridge 'row_changed' '原榜作品内容或发布日期已变化，已停止补链。'
    }
    $titles = @(Get-Nodes $cell | Where-Object { $_.Current.ClassName -match '__title_' })
    if ($titles.Count -ne 1) { Stop-Bridge 'ambiguous_control' '无法唯一确认官方视频标题入口。' }
    $tabs = @(Get-BrowserTabs $Context.Root)
    $sourceTabs = @($tabs | Where-Object { Test-ControlSelected $_ })
    if ($sourceTabs.Count -ne 1) { Stop-Bridge 'source_tab_changed' '无法确认原百应活动标签页。' }
    $before = @($tabs | ForEach-Object { Get-TabId $_ })
    $opened = $null
    $work = $null
    $primary = $null
    try {
        $script:LinkPhase = 'open-work'
        Invoke-ReportControl $titles[0] $PromotionId $Sku
        for ($attempt = 0; $attempt -lt 35; $attempt++) {
            Start-Sleep -Milliseconds 100
            Assert-TimeBudget
            Assert-Foreground
            $root = [System.Windows.Automation.AutomationElement]::FromHandle($script:TargetHandle)
            $nextTabs = @(Get-BrowserTabs $root)
            $after = @($nextTabs | ForEach-Object { Get-TabId $_ })
            if ($nextTabs.Count -eq $tabs.Count) { continue }
            $newId = Select-NewWorkTabId $before $after
            $opened = @($nextTabs | Where-Object { (Get-TabId $_) -ceq $newId })[0]
            $script:LinkPhase = 'read-work-address'
            $work = Read-ActiveWork $root $opened
            if ($work) { break }
        }
        if (!$work -or !$opened) { Stop-Bridge 'work_link_unavailable' '官方视频未打开可核实的抖音作品页，请在原窗口检查后重试。' }
        # Only the newly created native tab with the independently checked work
        # address/document may be closed. Pre-existing tabs are never closed.
        $close = @(Get-Nodes $opened | Where-Object {
            $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button -and
            $_.Current.Name -match '^(关闭标签页|关闭选项卡|Close tab)$'
        })
        $pattern = $null
        $script:LinkPhase = 'close-created-tab'
        if ($close.Count -ne 1 -or !$close[0].TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
            Stop-Bridge 'tab_close_unavailable' '无法安全关闭本次打开的作品标签页，已停止后续补链。'
        }
        Assert-Foreground
        if ((Read-ActiveWork $root $opened) -cne $work) { Stop-Bridge 'work_tab_changed' '作品活动标签已变化，已停止操作。' }
        $pattern.Invoke()
    } catch { $primary = $_ }
    finally {
        $phase = $script:LinkPhase
        try { Restore-SourceTab $sourceTabs[0] $PromotionId $Sku }
        catch { if (!$primary) { throw } }
        $script:LinkPhase = $phase
    }
    if ($primary) { throw $primary }
    return $work
}

try {
    $script:LinkPhase = 'capture-board'
    Initialize-Bridge
    $script:Deadline = [DateTime]::UtcNow.AddSeconds(120)
    $script:TargetHandle = [IntPtr]([long]$request.handle)
    $script:TargetPid = [int]$request.pid
    Assert-NumericId ([string]$request.sku) '商品编号'
    Assert-NumericId ([string]$request.promotionId) '推广编号'
    Restore-ExplicitWindow $script:TargetHandle $script:TargetPid
    $context = Get-ActionContext $script:TargetHandle $script:TargetPid ([string]$request.promotionId)
    $capture = Capture-Report $context ([string]$request.promotionId) ([string]$request.sku)
    $report = $capture.report
    foreach ($row in $report.rows) {
        if ($row.url) { continue }
        $context = Get-VerifiedReportContext $request.promotionId $request.sku
        $panel = Get-ReportPanel $context
        $grid = Get-ReportGrid $panel
        if (!$grid -or !(Test-SettlementDescending $grid)) { Stop-Bridge 'sort_unverified' '原榜排序已变化，已停止补链。' }
        $row.url = Read-RowWorkUrl $context $grid $row $request.promotionId $request.sku
    }
    $final = Get-VerifiedReportContext $request.promotionId $request.sku
    $panel = Get-ReportPanel $final
    $grid = Get-ReportGrid $panel
    $readback = @(Read-OfficialRows $grid $report.reportUrl $panel)
    if ($readback.Count -ne $report.rows.Count -or !(Test-SettlementDescending $grid)) { Stop-Bridge 'row_changed' '补链期间官方榜单发生变化。' }
    for ($index = 0; $index -lt $readback.Count; $index++) {
        foreach ($key in @('settlementRank','description','author','publishedAt','settlementAmountText','salesVolumeText')) {
            if ($readback[$index][$key] -cne $report.rows[$index][$key]) { Stop-Bridge 'row_changed' '补链期间官方原行发生变化，已停止保存。' }
        }
    }
    $result = [ordered]@{ ok=$true; report=$report; window=(Get-PublicWindow $final) }
} catch {
    $code = $_.Exception.Data['bridgeCode']
    $result = [ordered]@{ ok=$false; code=$(if ($code) { [string]$code } else { 'work_link_error' });
        error=$(if ($code) { $_.Exception.Message } else { '暂时无法读取官方作品链接，请保持本商品原榜打开后重试。' }) }
    $result['phase'] = $script:LinkPhase
    $result['row'] = $script:LinkRow
    if (!$code) { $result['line'] = $_.InvocationInfo.ScriptLineNumber; $result['exceptionType'] = $_.Exception.GetType().FullName }
}
[Console]::WriteLine(($result | ConvertTo-Json -Depth 12 -Compress))
