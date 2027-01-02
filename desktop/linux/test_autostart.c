/* Headless regression test: exercise the actual launcher autostart writer. */
#define main chavanni_desktop_main
#include "chavanni-desktop.c"
#undef main

static void assert_entry(const gchar *path, const gchar *exe, const gchar *expected_exec) {
    GError *error = NULL;
    GKeyFile *entry = g_key_file_new();
    g_assert_true(g_key_file_load_from_file(entry, path, G_KEY_FILE_NONE, &error));
    g_assert_no_error(error);

    gchar *try_exec = g_key_file_get_string(entry, "Desktop Entry", "TryExec", &error);
    g_assert_no_error(error);
    g_assert_cmpstr(try_exec, ==, exe);

    gchar *exec = g_key_file_get_string(entry, "Desktop Entry", "Exec", &error);
    g_assert_no_error(error);
    g_assert_cmpstr(exec, ==, expected_exec);

    g_free(try_exec);
    g_free(exec);
    g_key_file_unref(entry);
}

int main(void) {
    GError *error = NULL;
    gchar *tmp = g_dir_make_tmp("chavanni-autostart-XXXXXX", &error);
    g_assert_no_error(error);
    g_assert_nonnull(tmp);
    g_assert_true(g_setenv("XDG_CONFIG_HOME", tmp, TRUE));
    g_unsetenv("CHAVANNI_AUTOSTART_COMMAND");

    ChavanniApp app = {0};
    app.self_exe = g_strdup("/opt/chavanni/bin/chavanni-desktop");
    gchar *path = get_autostart_desktop_path();

    g_assert_true(set_autostart_enabled(&app, TRUE, &error));
    g_assert_no_error(error);
    assert_entry(path, app.self_exe, "\"/opt/chavanni/bin/chavanni-desktop\" --no-browser");

    gchar *wrapper = g_build_filename(tmp, "package wrapper", NULL);
    g_assert_true(g_file_set_contents(wrapper, "#!/bin/sh\nexit 0\n", -1, &error));
    g_assert_no_error(error);
    g_assert_cmpint(chmod(wrapper, 0755), ==, 0);

    gchar *command = g_shell_quote(wrapper);
    gchar *with_args = g_strconcat(command, " --portable 'two words'", NULL);
    gchar *expected = g_strdup_printf("\"%s\" \"--portable\" \"two words\" --no-browser", wrapper);
    g_assert_true(g_setenv("CHAVANNI_AUTOSTART_COMMAND", with_args, TRUE));
    g_assert_true(set_autostart_enabled(&app, TRUE, &error));
    g_assert_no_error(error);
    assert_entry(path, wrapper, expected);

    /* Invalid overrides must not replace a working autostart entry. */
    const gchar *invalid[] = {"relative-wrapper", "/nonexistent/chavanni-wrapper", "'unterminated", NULL};
    for (gint i = 0; invalid[i]; i++) {
        g_assert_true(g_setenv("CHAVANNI_AUTOSTART_COMMAND", invalid[i], TRUE));
        g_assert_false(set_autostart_enabled(&app, TRUE, &error));
        g_assert_nonnull(error);
        g_clear_error(&error);
        assert_entry(path, wrapper, expected);
    }

    g_assert_true(set_autostart_enabled(&app, FALSE, &error));
    g_assert_no_error(error);
    g_assert_false(g_file_test(path, G_FILE_TEST_EXISTS));

    g_assert_true(g_setenv("CHAVANNI_AUTOSTART_COMMAND", "", TRUE));
    g_assert_true(set_autostart_enabled(&app, TRUE, &error));
    g_assert_no_error(error);
    assert_entry(path, app.self_exe, "\"/opt/chavanni/bin/chavanni-desktop\" --no-browser");
    g_assert_true(set_autostart_enabled(&app, FALSE, &error));
    g_assert_no_error(error);

    gchar *dir = g_path_get_dirname(path);
    g_assert_cmpint(unlink(wrapper), ==, 0);
    g_assert_cmpint(rmdir(dir), ==, 0);
    g_assert_cmpint(rmdir(tmp), ==, 0);
    g_free(dir);
    g_free(expected);
    g_free(with_args);
    g_free(command);
    g_free(wrapper);
    g_free(path);
    g_free(app.self_exe);
    g_free(tmp);
    return 0;
}
