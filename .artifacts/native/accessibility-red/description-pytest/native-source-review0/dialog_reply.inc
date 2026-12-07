  void reply(Dialog &d, uint32_t kind, uint32_t result) {
    Builder builder(sizeof(MausDialogReplyV1));
    MausDialogReplyV1 reply{
        {d.identity.edit_revision, 0, MAUS_SOURCE_CONTROL, 0},
        d.spec.dialog_id,
        d.spec.input_revision,
        result,
        0,
        {}};
    std::vector<MausDialogFieldV1> fields;
    std::vector<uint64_t> created;
    // Reserve tracking before creating any blob so allocation failure cannot
    // leave a token outside the rollback list.
    created.reserve(d.fields.size());
    try {
      if (result != MAUS_DIALOG_CANCEL || kind == MAUS_COMMAND_DIALOG_CHANGE) {
        for (auto &field : d.fields) {
          auto value = field.spec;
          value.label = {};
          value.help = {};
          value.choices = {0, 0, sizeof(MausChoiceV1), 0};
          if (field.changed)
            value.flags |= MAUS_FIELD_CHANGED;
          if (field.spec.flags & MAUS_FIELD_CHOICE) {
            auto index = SendMessageW(field.input, CB_GETCURSEL, 0, 0);
            require(index >= 0 &&
                        static_cast<size_t>(index) < field.choices.size(),
                    L"Select a choice");
            value.value.kind = MAUS_VALUE_U64;
            value.value.data.u64 = field.choices[index].first;
          } else if (field.spec.value.kind == MAUS_VALUE_BOOL) {
            value.value.data.u64 =
                SendMessageW(field.input, BM_GETCHECK, 0, 0) == BST_CHECKED;
          } else if (field.spec.value.kind == MAUS_VALUE_TEXT ||
                     field.spec.value.kind == MAUS_VALUE_TEXT_TOKEN) {
            value.value.kind = MAUS_VALUE_TEXT_TOKEN;
            value.value.data.u64 = host_.make_blob(
                d.spec.dialog_id, d.spec.input_revision, MAUS_BLOB_UTF16,
                utf16(control_text(field.input)));
            created.push_back(value.value.data.u64);
          } else if (field.spec.value.kind == MAUS_VALUE_TEXT_LIST ||
                     field.spec.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN) {
            value.value.kind = MAUS_VALUE_TEXT_LIST_TOKEN;
            value.value.data.u64 = host_.make_blob(
                d.spec.dialog_id, d.spec.input_revision, MAUS_BLOB_UTF16_LIST,
                list_bytes(decode_list(control_text(field.input))));
            created.push_back(value.value.data.u64);
          } else
            value.value =
                parse_number(control_text(field.input), field.spec.value.kind);
          fields.push_back(value);
        }
      }
      reply.fields = builder.array(fields);
      builder.set(reply);
      auto result_code =
          host_.enqueue(d.identity, kind, builder.bytes.data(),
                        static_cast<uint32_t>(builder.bytes.size()));
      require(result_code == MAUS_OK, L"Dialog reply queue failed",
              result_code);
    } catch (...) {
      for (auto token : created)
        host_.blobs.erase(token);
      throw;
    }
  }
