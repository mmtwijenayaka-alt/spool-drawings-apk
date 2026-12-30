# Keep AndroidBridge methods for WebView JS interface
-keepclassmembers class com.shawgroup.spooldrawings.MainActivity$AndroidBridge {
    @android.webkit.JavascriptInterface <methods>;
}
