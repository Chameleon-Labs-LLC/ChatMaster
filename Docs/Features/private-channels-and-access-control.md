# Private Channels & Access Control

## Overview

ChatMaster lets you create personal private channels on the server, invite friends, and manage who can see and participate in your space. Inspired by classic BBS private areas, it uses Discord's permission system to give you your own corner of the server -- hidden from everyone else by default.

Beyond private channels, ChatMaster also offers a key-based permission system for protecting any channel, and self-assignable roles so you can join interest groups on your own.

---

## Features

### Getting Access to the Private Area

Before you can see private channels, you need to toggle the access role on your account.

**Show or hide the private area:**
```
/toggleaccess
```

This command adds or removes the server's "access role" from your account. When the role is on, you can see the private channel category. When it is off, the entire private area is hidden from your channel list.

- You can run `/toggleaccess` at any time to switch it on or off.
- The access role is configured by your server admin. It controls visibility of the private channel category as a whole.
- If you just created a private channel but cannot see it, run `/toggleaccess` to make sure you have the access role.

---

### Creating Your Private Channel

Once you have access to the private area, you can create your own channel.

**Jump to or create your private channel:**
```
/private create
```
If you already have a private channel, this shows you a link to it. If you do not have one yet, it prompts you to provide a name.

**Create a channel with a custom name:**
```
/private create name:my-hangout
```
This creates a new text channel with the name you choose, placed in the server's private channel category. The channel is:

- Hidden from everyone by default (only you, the bot, and anyone with the access role can see it).
- Owned by you, so you can invite and uninvite other members.

**Create a channel with a key requirement:**
```
/private create name:vip-lounge required_key:vip_access
```
This creates a private channel that additionally requires other users to hold the `vip_access` key before they can join. Useful if you want an extra layer of access control beyond simple invitations.

**Important notes:**
- By default, each user is limited to **one private channel**. If you try to create a second one, the bot will show you your existing channel instead.
- If you need multiple private channels, ask a server admin to grant you the `private_multi` key.
- If you see "You are not allowed to create private channels," it means an admin has restricted your access with a `no_private` key. Contact a moderator to resolve this.

---

### Inviting & Managing Access

You control who can enter your private channel.

**Invite someone to your channel:**
```
/invite_channel user:@FriendName
```
This immediately grants the specified user permission to view, send messages in, and read the history of the channel you are currently in. The invited user receives a DM notification letting them know they have been added.

You can also specify a different channel:
```
/invite_channel user:@FriendName channel:#my-hangout
```

**Remove someone's access:**
```
/uninvite_channel user:@FriendName
```
This revokes the user's permission to see your channel. You can also target a specific channel:
```
/uninvite_channel user:@FriendName channel:#my-hangout
```

**Who can invite and uninvite?**
- The channel owner (the person who created it).
- Any server moderator or admin.

**Get a server invite link:**
```
/invite_server
```
This generates a Discord invite link to the server itself, which you can share with people outside the server. This is not the same as channel access -- it invites someone to join the Discord server.

---

### Key-Based Permissions

Keys are named capabilities that admins and moderators can grant to users. They act like digital passes: some unlock access to protected channels, while others enable or restrict specific features.

**View your current keys:**
```
/key mine
```
This shows all the keys you currently hold, including:
- The key name (e.g., `vip_access`, `private_multi`).
- Whether it is a guild (server-specific) or global key.
- How many uses remain (or unlimited).
- When it expires (or never).

**Check if you can access a protected channel:**
```
/channel check channel:#vip-lounge
```
This tells you whether the channel requires a key, and if so, whether you have it.

**Join a key-protected channel:**
```
/channel join channel:#vip-lounge
```
If you hold the required key, this command grants you access to the channel. Your key remains valid for future use -- it is not consumed when you join.

**How keys work:**
- Keys are granted by moderators or admins using `/key grant`.
- A key can have **limited uses** (e.g., 5 uses) or be **unlimited**.
- A key can have a **time limit** (e.g., expires after 24 hours) or **never expire**.
- When you receive a key, you get a DM notification with the details.
- Some special keys control features rather than channel access. For example, the `noai` key blocks access to all AI chatbot features, and the `private_multi` key allows you to create more than one private channel.

---

### Self-Assignable Roles

Server admins can designate certain roles as "self-assignable," letting you join or leave them on your own without needing a moderator.

**See available roles:**
```
/role list
```
This shows all roles that are available for self-assignment, along with their descriptions (if provided by the admin).

**Join a role:**
```
/role join role:AI Coding
```
Adds the role to your account. This might give you access to role-specific channels, change your name color, or simply mark your interests.

**Leave a role:**
```
/role leave role:AI Coding
```
Removes the role from your account. You can rejoin at any time.

---

### Admin Features

Server administrators and moderators have additional tools for managing private channels and access control. These are summarized briefly here for awareness.

**Transfer channel ownership:**
```
/private transfer channel:#old-channel new_owner:@NewUser
```
Moves ownership of a private channel to another user. The new owner gains full permissions, and the previous owner's explicit access is removed. Requires the Manage Channels permission.

**Grant a key to a user:**
```
/key grant user:@Member key:vip_access
```
Gives a user a specific key. Admins can optionally set usage limits and expiration:
```
/key grant user:@Member key:channel_invite uses:5 minutes:1440
```
This grants a key with 5 uses that expires in 24 hours (1440 minutes).

**Revoke a key:**
```
/key revoke user:@Member key:vip_access
```
Removes a previously granted key from a user.

**Protect a channel with a key requirement:**
```
/channel require_key channel:#special-room key:vip_access
```
Users must hold the specified key and use `/channel join` to gain access.

**Remove key protection from a channel:**
```
/channel remove_key channel:#special-room
```
Returns the channel to normal permission rules.

**Add a self-assignable role:**
```
/role add role:Art or Music description:For creative people
```
Makes a role available for users to self-assign via `/role join`.

**Remove a self-assignable role:**
```
/role remove role:Art or Music
```
Removes a role from the self-assignable list. Users who already have the role keep it.

---

## Common Questions

**Q: I created a private channel but I cannot see it. What happened?**
Run `/toggleaccess` to make sure you have the access role. Without it, the entire private channel category is hidden from your channel list.

**Q: Can I have more than one private channel?**
By default, you are limited to one. If you need more, ask a server admin to grant you the `private_multi` key.

**Q: Someone I uninvited can still see my channel. Why?**
If they have the server's access role and the category is configured to grant visibility to that role, they may still see the channel. Ask a moderator to help adjust the channel permissions if needed.

**Q: What happens to my channel if I leave the server?**
The channel remains on the server. An admin can transfer ownership to someone else using `/private transfer`.

**Q: How do I know if a channel requires a key?**
Use `/channel check channel:#channel-name`. It will tell you the required key name and whether you have it.

**Q: I have the right key but still cannot see the channel. What do I do?**
Having the key alone does not automatically grant access. You need to run `/channel join channel:#channel-name` to use your key and gain access.

**Q: Do keys get used up when I join a channel?**
No. When you use `/channel join`, the bot checks that you have the key but does not consume a use. The key remains valid for future use.

**Q: How do I know what keys I have?**
Run `/key mine` to see all your current keys, their remaining uses, and expiration times.

**Q: Can I invite someone to a key-protected channel?**
If the person does not have the required key and you are not a moderator, the bot will block the invite and tell you they need the key first. Moderators can bypass this restriction.

**Q: What are self-assignable roles used for?**
Admins create them to let users opt in to interest groups, notification roles, or access tiers without needing to ask a moderator every time. Common examples include topic roles (e.g., "AI Coding," "Art or Music") or notification roles.
