# The members of one posixGroup, read over verified LDAPS.
#
# Run on a Proxmox node, which has Net::LDAP for its own LDAP realms: perl -e "$(cat ldap-group.pl)",
# with {"servers": [...], "port": 636, "ca": FILE or FOLDER, "bind_dn": DN, "password": "...",
# "group_dn": DN} as JSON on standard input, never in an argument. Prints {"server": NAME,
# "members": [...]}. The servers are asked in order, and the next only when one can't be
# reached. Whatever goes wrong ends with exit 2 and no members, so that a directory that is down
# or refuses the login never looks like an empty group.
use strict;
use warnings;
use JSON;
use Net::LDAP;

sub stop { print STDERR "ldap-group: $_[0]\n"; exit 2 }

my $in = eval { local $/; decode_json(<STDIN>) } or stop("the input is no JSON");
for my $name (qw(servers ca bind_dn password group_dn)) { stop("$name is missing") unless $in->{$name} }

my ($ldap, $server, @tried);
for my $name (@{ $in->{servers} }) {
    # verify: the certificate and that it is this server's.
    $ldap = Net::LDAP->new("ldaps://$name", port => $in->{port} || 636, timeout => 10, verify => 'require',
                           (-d $in->{ca} ? 'capath' : 'cafile') => $in->{ca});
    if ($ldap) { $server = $name; last }
    push @tried, "$name: $@";
}
stop("no server can be reached with a certificate that counts (" . join('; ', @tried) . ")") unless $ldap;

my $bind = $ldap->bind($in->{bind_dn}, password => $in->{password});
stop("$server refuses the login of $in->{bind_dn}: " . $bind->error_name) if $bind->code;
my $found = $ldap->search(base => $in->{group_dn}, scope => 'base', filter => '(objectClass=posixGroup)', attrs => ['memberUid']);
stop("$server has no group $in->{group_dn}: " . $found->error_name) if $found->code;
stop("$server has no posixGroup $in->{group_dn}, or $in->{bind_dn} may not read it") if $found->count != 1;
print encode_json({ server => $server, members => [sort $found->entry(0)->get_value('memberUid')] }), "\n";
$ldap->unbind;
