$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$env:JAVA_HOME='C:\Program Files\Android\Android Studio\jbr'
$sdk='C:\Users\DELL\AppData\Local\Android\Sdk'
$b="$sdk\build-tools\36.0.0"
$jar="$sdk\platforms\android-37.0\android.jar"
$env:PATH="$env:JAVA_HOME\bin;C:\Windows\System32;$env:PATH"
function Invoke-BuildStep { $exe,$params=$args; & $exe @params; if ($LASTEXITCODE) { throw "Failed $args" } }
New-Item -ItemType Directory -Force private,out | Out-Null
if (!(Test-Path private/release.p12)) {
  [guid]::NewGuid().ToString('N') | Set-Content private/pass
  Invoke-BuildStep keytool.exe -genkeypair -keystore private/release.p12 '-storepass:file' private/pass -alias mobile -keyalg RSA -keysize 3072 -validity 10000 -dname CN=NPrometheus
}
foreach ($app in 'Chat','Upload') {
  $pkg="net.nprometheus.$($app.ToLower())"
  $dir="out/$app"
  New-Item -ItemType Directory -Force "$dir/classes" | Out-Null
  "<manifest xmlns:android='http://schemas.android.com/apk/res/android' package='$pkg' android:versionCode='2' android:versionName='1.1'><uses-sdk android:minSdkVersion='26' android:targetSdkVersion='36'/><uses-permission android:name='android.permission.INTERNET'/><application android:allowBackup='false' android:usesCleartextTraffic='true' android:label='NP $app' android:theme='@android:style/Theme.Material.Light.NoActionBar'><activity android:name='net.nprometheus.Main' android:exported='true'><intent-filter><action android:name='android.intent.action.MAIN'/><category android:name='android.intent.category.LAUNCHER'/></intent-filter></activity></application></manifest>" | Set-Content "$dir/AndroidManifest.xml"
  Invoke-BuildStep "$b\aapt2.exe" link -I $jar --manifest "$dir/AndroidManifest.xml" -o "$dir/raw.apk"
  Invoke-BuildStep javac.exe -encoding UTF-8 --release 8 -classpath $jar -d "$dir/classes" Main.java
  Invoke-BuildStep jar.exe cf "$dir/code.jar" -C "$dir/classes" .
  Invoke-BuildStep java.exe -cp "$b\lib\d8.jar" com.android.tools.r8.D8 --release --min-api 26 --lib $jar --output $dir "$dir/code.jar"
  Invoke-BuildStep jar.exe uf "$dir/raw.apk" -C $dir classes.dex
  Invoke-BuildStep "$b\zipalign.exe" -f 4 "$dir/raw.apk" "$dir/aligned.apk"
  Invoke-BuildStep java.exe -jar "$b\lib\apksigner.jar" sign --ks private/release.p12 --ks-pass file:private/pass --out "NP-$app.apk" "$dir/aligned.apk"
  Invoke-BuildStep java.exe -jar "$b\lib\apksigner.jar" verify --verbose "NP-$app.apk"
}



